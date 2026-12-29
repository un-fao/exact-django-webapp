import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from unittest import mock

from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.conf import settings
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.db.models.signals import post_delete
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from api.models import ApplicationParameter, Country, CustomUser, Project, ProjectMembership
from api.utilities import copy_project
from ipcc.models import GlobalWarmingPotential

from .models import BiodiversityMap
from .serializers import SaveMapSerializer
from .views import MAX_FILE_BYTES

LOCK_MINUTES = 30


def map_file(content=b"first"):
    return b"EXACTBM\x01" + content


def map_url(project_id):
    return f"/api/biodiversity-maps/{project_id}/"


def file_url(project_id):
    return f"{map_url(project_id)}file/"


def put_map(client, project_id, content, base_revision):
    return client.put(map_url(project_id), {"file": SimpleUploadedFile("map.bin", content), "base_revision": base_revision})


def create_project(owner, name="Biodiversity Map Test Project"):
    # Not api.tests.factories: importing it reads reference data, which CI's database does not have.
    country = Country.objects.get_or_create(name="Biodiversity Map Test Country")[0]
    gwp = GlobalWarmingPotential.objects.get_or_create(name="Biodiversity Map Test GWP", defaults={"co2": 1, "ch4": 28, "n2o": 265})[0]
    project = Project.objects.create(
        owner=owner, name=name, country=country, gw_potential=gwp,
        implementation_years=5, start_year_of_activities=2025, last_year_of_accounting=2045,
    )
    ProjectMembership.objects.create(user=owner, project=project, group=Group.objects.get(name="Admin"))
    return project


class BiodiversityMapTestBase(APITestCase):
    def setUp(self):
        ApplicationParameter.objects.update_or_create(name="project_lock_expiration_time_minutes", defaults={"value": LOCK_MINUTES})
        self.owner = CustomUser.objects.create_user(email="map-owner@example.com", first_name="Ada", last_name="Owner")
        self.viewer = CustomUser.objects.create_user(email="map-viewer@example.com")
        self.outsider = CustomUser.objects.create_user(email="map-outsider@example.com")
        self.project = create_project(self.owner)
        ProjectMembership.objects.create(user=self.viewer, project=self.project, group=Group.objects.get(name="Second Reviewer"))
        self.client.force_authenticate(self.owner)

    def put(self, content=map_file(), base_revision=0):
        return put_map(self.client, self.project.pk, content, base_revision)

    def store_map(self, **fields):
        return BiodiversityMap.objects.create(**{"project": self.project, "file": map_file(), "revision": 1, "updated_by": self.owner, **fields})

    def stored_file(self):
        return bytes(BiodiversityMap.objects.get(project=self.project).file)

    def assert_refused(self, response, http_status, code):
        self.assertEqual(response.status_code, http_status, response.content)
        self.assertEqual(response.json()["code"], code)
        self.assertIn("details", response.json())


class FeatureFlagTests(BiodiversityMapTestBase):
    @override_settings(BIODIVERSITY_MAP_ENABLED=False)
    def test_every_endpoint_is_404_when_off_even_signed_out(self):
        for user in (self.owner, None):
            self.client.force_authenticate(user)
            with self.subTest(user=user):
                self.assertEqual(self.client.get(map_url(self.project.pk)).status_code, 404)
                self.assertEqual(self.client.get(file_url(self.project.pk)).status_code, 404)
                self.assertEqual(self.put().status_code, 404)
                self.assertEqual(self.client.options(map_url(self.project.pk)).status_code, 404)
        self.assertFalse(BiodiversityMap.objects.exists())

    def test_only_an_explicit_true_turns_it_on(self):
        for value, expected in ((None, "False"), ("", "False"), ("false", "False"), ("true", "True")):
            env = {**os.environ, "BIODIVERSITY_MAP_ENABLED": value or ""}
            if value is None:
                del env["BIODIVERSITY_MAP_ENABLED"]
            with self.subTest(value=value):
                result = subprocess.run(
                    [sys.executable, "-c", "from djangoexact import settings; print(settings.BIODIVERSITY_MAP_ENABLED)"],
                    cwd=settings.BASE_DIR, env=env, capture_output=True, text=True, check=True,
                )
                self.assertEqual(result.stdout.split()[-1], expected)


@override_settings(BIODIVERSITY_MAP_ENABLED=True)
class AccessTests(BiodiversityMapTestBase):
    def responses(self, project_id):
        return [
            self.client.get(map_url(project_id)),
            self.client.get(file_url(project_id)),
            put_map(self.client, project_id, map_file(), 0),
        ]

    def test_signed_out_is_401(self):
        self.client.force_authenticate(None)
        self.assertEqual([r.status_code for r in self.responses(self.project.pk)], [401, 401, 401])

    def test_someone_outside_the_project_is_403(self):
        self.client.force_authenticate(self.outsider)
        self.assertEqual([r.status_code for r in self.responses(self.project.pk)], [403, 403, 403])

    def test_unknown_project_is_404(self):
        for project_id in (0, 10**30):
            with self.subTest(project_id=project_id):
                self.assertEqual([r.status_code for r in self.responses(project_id)], [404, 404, 404])

    def test_viewer_reads_but_cannot_save(self):
        self.store_map()
        self.client.force_authenticate(self.viewer)
        metadata, file, save = self.responses(self.project.pk)
        self.assertEqual(metadata.status_code, 200)
        self.assertEqual(file.content, map_file())
        self.assertEqual(save.status_code, 403)


@override_settings(BIODIVERSITY_MAP_ENABLED=True)
class ReadTests(BiodiversityMapTestBase):
    def test_a_map_never_saved_has_revision_0_and_no_file(self):
        response = self.client.get(map_url(self.project.pk))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"revision": 0, "updated_at": None, "updated_by": None})
        self.assertEqual(self.client.get(file_url(self.project.pk)).status_code, 404)

    def test_metadata_does_not_read_the_file(self):
        self.store_map()
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(map_url(self.project.pk))
        self.assertEqual(response.json()["revision"], 1)
        self.assertEqual(
            response.json()["updated_by"],
            {"id": self.owner.pk, "first_name": "Ada", "last_name": "Owner", "email": "map-owner@example.com"},
        )
        map_queries = [q["sql"] for q in queries if BiodiversityMap._meta.db_table in q["sql"]]
        self.assertEqual(len(map_queries), 1)
        self.assertNotIn('"file"', map_queries[0])

    def test_file_is_served_as_uncached_bytes(self):
        self.store_map(file=map_file(b"\x00\xff"))
        response = self.client.get(file_url(self.project.pk))
        self.assertEqual(response.content, map_file(b"\x00\xff"))
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertEqual(response["Cache-Control"], "no-store")


@override_settings(BIODIVERSITY_MAP_ENABLED=True)
class SaveTests(BiodiversityMapTestBase):
    def test_first_save_is_revision_1(self):
        response = self.put()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["revision"], 1)
        self.assertEqual(response.json()["updated_by"]["id"], self.owner.pk)
        self.assertEqual(self.stored_file(), map_file())

    def test_next_save_replaces_file_editor_and_date(self):
        self.store_map(updated_by=self.viewer)
        long_ago = timezone.now() - timedelta(days=1)
        BiodiversityMap.objects.update(updated_at=long_ago)

        response = self.put(map_file(b"second"), base_revision=1)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["revision"], 2)
        saved = BiodiversityMap.objects.get(project=self.project)
        self.assertEqual((bytes(saved.file), saved.revision, saved.updated_by), (map_file(b"second"), 2, self.owner))
        self.assertGreater(saved.updated_at, long_ago)

    def test_a_save_sends_the_file_to_the_database_once(self):
        for base_revision in (0, 1):
            with self.subTest(base_revision=base_revision), CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.put(base_revision=base_revision).status_code, 200)
            map_queries = [q["sql"] for q in queries if BiodiversityMap._meta.db_table in q["sql"]]
            self.assertEqual(len([sql for sql in map_queries if '"file"' in sql]), 1, map_queries)

    def test_stale_save_is_refused_and_keeps_the_saved_map(self):
        self.store_map(revision=3, updated_by=self.viewer)
        for base_revision in (0, 2, 4, 10**30):
            with self.subTest(base_revision=base_revision):
                response = self.put(map_file(b"stale"), base_revision)
                self.assert_refused(response, 409, "conflict")
                self.assertEqual(response.json()["current"]["revision"], 3)
                self.assertEqual(response.json()["current"]["updated_by"]["id"], self.viewer.pk)
        self.assertEqual(self.stored_file(), map_file())

    def test_sending_the_same_save_again_is_not_a_conflict(self):
        for base_revision in (0, 1):
            with self.subTest(base_revision=base_revision):
                first = self.put(map_file(b"same"), base_revision)
                again = self.put(map_file(b"same"), base_revision)
                self.assertEqual((again.status_code, again.json()), (200, first.json()))

        self.assert_refused(self.put(map_file(b"different"), base_revision=1), 409, "conflict")
        BiodiversityMap.objects.update(updated_by=self.viewer)
        self.assert_refused(self.put(map_file(b"same"), base_revision=1), 409, "conflict")

    def put_while(self, change):
        def receive_upload(**kwargs):
            change()
            return SaveMapSerializer(**kwargs)

        with mock.patch("biodiversity_map.views.SaveMapSerializer", side_effect=receive_upload):
            return self.put()

    def test_member_removed_during_the_upload_is_403(self):
        response = self.put_while(ProjectMembership.objects.filter(user=self.owner, project=self.project).delete)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(BiodiversityMap.objects.exists())

    def test_project_finalized_during_the_upload_is_403(self):
        response = self.put_while(lambda: Project.objects.filter(pk=self.project.pk).update(is_finalized=True))
        self.assert_refused(response, 403, "finalized")
        self.assertFalse(BiodiversityMap.objects.exists())

    def test_later_revision_of_a_map_never_saved_is_a_conflict(self):
        response = self.put(base_revision=1)
        self.assert_refused(response, 409, "conflict")
        self.assertEqual(response.json()["current"]["revision"], 0)

    def test_incomplete_or_malformed_fields_are_400(self):
        upload = SimpleUploadedFile("map.bin", map_file())
        for name, data in {
            "nothing": {},
            "no file": {"base_revision": 0},
            "file sent as text": {"file": "EXACTBM", "base_revision": 0},
            "no base_revision": {"file": upload},
            "empty base_revision": {"file": upload, "base_revision": ""},
            "base_revision not a number": {"file": upload, "base_revision": "abc"},
            "fractional base_revision": {"file": upload, "base_revision": "1.5"},
            "negative base_revision": {"file": upload, "base_revision": -1},
        }.items():
            with self.subTest(name):
                self.assert_refused(self.client.put(map_url(self.project.pk), data), 400, "invalid")
        self.assertFalse(BiodiversityMap.objects.exists())

    def test_file_without_the_map_signature_is_400(self):
        for content in (b"", b"EXACT", b"PK\x03\x04 a zip"):
            with self.subTest(content=content):
                self.assert_refused(self.put(content), 400, "not_a_map")

    def test_file_over_20_mb_is_413_and_exactly_20_mb_is_saved(self):
        largest = map_file().ljust(MAX_FILE_BYTES, b"\0")
        self.assert_refused(self.put(largest + b"\0"), 413, "too_large")
        self.assertFalse(BiodiversityMap.objects.exists())
        self.assertEqual(self.put(largest).status_code, 200)

    def test_finalized_and_archived_projects_are_403(self):
        for field, code in (("is_finalized", "finalized"), ("is_archived", "archived")):
            Project.objects.filter(pk=self.project.pk).update(is_finalized=False, is_archived=False)
            Project.objects.filter(pk=self.project.pk).update(**{field: True})
            with self.subTest(code):
                self.assert_refused(self.put(), 403, code)
        self.assertFalse(BiodiversityMap.objects.exists())

    def lock(self, user, minutes_ago=0):
        locked_at = timezone.now() - timedelta(minutes=minutes_ago)
        Project.objects.filter(pk=self.project.pk).update(is_locked=True, locked_by=user, locked_at=locked_at, lock_updated_at=locked_at)

    def test_locked_by_another_user_is_409(self):
        self.lock(self.viewer)
        self.assert_refused(self.put(), 409, "locked")
        self.assertFalse(BiodiversityMap.objects.exists())

    def test_staff_and_superusers_save_despite_the_lock(self):
        self.lock(self.viewer)
        for revision, role in enumerate(("is_staff", "is_superuser")):
            CustomUser.objects.filter(pk=self.owner.pk).update(**{"is_staff": False, "is_superuser": False, role: True})
            self.owner.refresh_from_db()
            with self.subTest(role):
                self.assertEqual(self.put(base_revision=revision).status_code, 200)

    def test_saving_leaves_the_project_and_its_lock_unchanged(self):
        def project_rows():
            return Project.objects.filter(pk=self.project.pk).values().get(), self.project.history.count()

        for revision, (name, holder, minutes_ago) in enumerate(
            (("own lock", self.owner, 0), ("another user's expired lock", self.viewer, LOCK_MINUTES + 1))
        ):
            self.lock(holder, minutes_ago)
            before = project_rows()
            with self.subTest(name):
                self.assertEqual(self.put(base_revision=revision).status_code, 200)
                self.assertEqual(project_rows(), before)

    def test_maps_are_never_copied_into_the_audit_log(self):
        self.put()
        self.put(base_revision=1)
        saved = BiodiversityMap.objects.get(project=self.project)
        saved.save()
        saved.delete()
        self.assertFalse(auditlog.contains(BiodiversityMap))
        self.assertFalse(LogEntry.objects.filter(content_type__app_label="biodiversity_map").exists())


@override_settings(BIODIVERSITY_MAP_ENABLED=True)
class ProjectLifecycleTests(BiodiversityMapTestBase):
    def setUp(self):
        super().setUp()
        self.store_map()

    def assert_project_and_map_deleted(self):
        self.assertFalse(Project.objects.filter(pk=self.project.pk).exists())
        self.assertFalse(BiodiversityMap.objects.exists())
        connection.check_constraints()

    def test_project_copy_has_no_map(self):
        copy = copy_project(Project.objects.get(pk=self.project.pk), self.owner)
        self.assertFalse(BiodiversityMap.objects.filter(project=copy).exists())
        self.assertEqual(self.stored_file(), map_file())

    def test_deleted_through_the_api_even_after_the_prototype_is_turned_off(self):
        with override_settings(BIODIVERSITY_MAP_ENABLED=False):
            response = self.client.delete(f"/api/projects/{self.project.pk}/")
        self.assertEqual(response.status_code, 204, response.content)
        self.assert_project_and_map_deleted()

    def test_deleted_with_the_project_by_the_orm(self):
        self.project.delete()
        self.assert_project_and_map_deleted()

    def test_map_outlives_the_user_who_last_saved_it(self):
        BiodiversityMap.objects.update(updated_by=self.viewer)
        self.viewer.delete()
        self.assertIsNone(self.client.get(map_url(self.project.pk)).json()["updated_by"])


@unittest.skipUnless(connection.vendor == "postgresql", "needs row locks")
@override_settings(BIODIVERSITY_MAP_ENABLED=True)
class ConcurrentSaveTests(SimpleTestCase):
    """Two transactions on two connections, so the rows are really committed.

    Not a TransactionTestCase: its teardown would empty every table of a test database kept with --keepdb.
    """

    databases = {"default"}

    def setUp(self):
        self.user = CustomUser.objects.create_user(email="map-concurrent@example.com")
        self.addCleanup(self.user.delete)
        self.project = create_project(self.user, name="Biodiversity Map Concurrent Project")
        self.addCleanup(self.project.gw_potential.delete)
        self.addCleanup(self.project.country.delete)
        parameter, is_new = ApplicationParameter.objects.get_or_create(name="project_lock_expiration_time_minutes", defaults={"value": LOCK_MINUTES})
        if is_new:
            self.addCleanup(parameter.delete)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def on_another_connection(self, request):
        client = APIClient()
        client.force_authenticate(self.user)
        try:
            return request(client)
        finally:
            connection.close()

    def run_while_the_first_is_uncommitted(self, first, second):
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                first_response = first(self.client)
                waiting = pool.submit(self.on_another_connection, second)
                self.wait_until_blocked_by_us()
            return first_response, waiting.result(timeout=30)

    def save(self, content, base_revision=0):
        return lambda client: put_map(client, self.project.pk, map_file(content), base_revision)

    def delete_project(self, client):
        return client.delete(f"/api/projects/{self.project.pk}/")

    def wait_until_blocked_by_us(self):
        deadline = time.monotonic() + 30
        with connection.cursor() as cursor:
            while time.monotonic() < deadline:
                cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))")
                if cursor.fetchone()[0]:
                    return
                time.sleep(0.05)
        self.fail("The second save never waited for the first")

    def assert_second_save_loses(self, base_revision):
        first, second = self.run_while_the_first_is_uncommitted(self.save(b"first", base_revision), self.save(b"second", base_revision))

        self.assertEqual((first.status_code, first.json()["revision"]), (200, base_revision + 1))
        self.assertEqual((second.status_code, second.json()["code"]), (409, "conflict"))
        self.assertEqual(second.json()["current"]["revision"], base_revision + 1)
        saved = BiodiversityMap.objects.get(project=self.project)
        self.assertEqual((bytes(saved.file), saved.revision), (map_file(b"first"), base_revision + 1))

    def test_of_two_first_saves_one_wins(self):
        self.assert_second_save_loses(base_revision=0)

    def test_of_two_later_saves_one_wins(self):
        BiodiversityMap.objects.create(project=self.project, file=map_file(b"original"), revision=1)
        self.assert_second_save_loses(base_revision=1)

    def test_project_deleted_during_the_first_save_goes_with_its_map(self):
        saved, deleted = self.run_while_the_first_is_uncommitted(self.save(b"first"), self.delete_project)
        self.assertEqual((saved.status_code, deleted.status_code), (200, 204))
        self.assertFalse(Project.objects.filter(pk=self.project.pk).exists())
        self.assertFalse(BiodiversityMap.objects.exists())

    def test_project_locked_during_its_deletion_stays_deleted(self):
        with ThreadPoolExecutor(1) as pool:
            lock_requests = []

            def lock_project_midway(**kwargs):
                request = pool.submit(self.on_another_connection, lambda client: client.post(f"/api/projects/{self.project.pk}/lock/"))
                lock_requests.append(request)
                wait([request], timeout=3)

            post_delete.connect(lock_project_midway, sender=ProjectMembership)
            self.addCleanup(post_delete.disconnect, lock_project_midway, sender=ProjectMembership)
            deleted = self.delete_project(self.client)
            locked = lock_requests[0].result(timeout=30)

        self.assertEqual((deleted.status_code, locked.status_code), (204, 200))
        self.assertFalse(Project.objects.filter(pk=self.project.pk).exists())

    def test_first_save_during_a_project_deletion_is_404(self):
        deleted, saved = self.run_while_the_first_is_uncommitted(self.delete_project, self.save(b"first"))
        self.assertEqual((deleted.status_code, saved.status_code), (204, 404))
