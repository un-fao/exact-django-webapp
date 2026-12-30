from datetime import date

from django.test import TestCase

from release_notes.models import ReleaseNote

PAGE_URL = "/api/blog/ui/"


class ReleaseNotesPageTests(TestCase):
    def test_lists_every_release_newest_first_with_its_changes(self):
        older = ReleaseNote.objects.create(month=date(2026, 11, 1), summary="Autumn release")
        older.changes.create(kind="improved", text="Faster reports.")
        newer = ReleaseNote.objects.create(month=date(2026, 12, 1))
        newer.changes.create(kind="new", text="Added maps.")
        newer.changes.create(kind="fixed", text="Repaired names.")

        with self.assertNumQueries(2):
            response = self.client.get(PAGE_URL)

        self.assertEqual(response.status_code, 200)
        self.assertRegex(
            response.content.decode(),
            r"(?s)December 2026.*New.*Added maps\..*Fixed.*Repaired names\."
            r".*November 2026.*Autumn release.*Improved.*Faster reports\.",
        )

    def test_markup_in_a_note_shows_as_characters(self):
        note = ReleaseNote.objects.create(month=date(2026, 12, 1), summary="<i>Winter</i>")
        note.changes.create(kind="new", text="<script>alert(1)</script>")
        response = self.client.get(PAGE_URL)
        self.assertContains(response, "&lt;i&gt;Winter&lt;/i&gt;")
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(response, "<script>alert")

    def test_opens_without_any_release(self):
        self.assertEqual(self.client.get(PAGE_URL).status_code, 200)

    def test_old_detail_links_lead_to_the_page(self):
        for slug in ("11-2026", "1-0", "never-existed"):
            with self.subTest(slug=slug):
                self.assertRedirects(self.client.get(f"{PAGE_URL}{slug}/"), PAGE_URL)


class PostsApiTests(TestCase):
    def test_the_posts_api_is_gone(self):
        for url in ("/api/blog/posts/", "/api/blog/posts/1/"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url, {"title": "x", "content": "x"}).status_code, 404)
