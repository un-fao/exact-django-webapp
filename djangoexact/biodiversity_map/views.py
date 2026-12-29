from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

import api.utilities as utils
from api.models import Project
from api.security import check_permission

from .models import BiodiversityMap
from .serializers import MapMetadataSerializer, SaveMapSerializer

MAX_FILE_BYTES = 20 * 1024 * 1024
MAP_FILE_SIGNATURE = b"EXACTBM"


def refusal(http_status, code, message, **extra):
    return Response({**utils.error(message), "code": code, **extra}, status=http_status)


def map_metadata(project):
    saved = BiodiversityMap.objects.defer("file").select_related("updated_by").filter(project=project).first()
    return MapMetadataSerializer(saved or BiodiversityMap(revision=0)).data


def project_state_refusal(project, user):
    if project.is_archived:
        return refusal(status.HTTP_403_FORBIDDEN, "archived", "The map of an archived project cannot be changed")
    if project.is_finalized:
        return refusal(status.HTTP_403_FORBIDDEN, "finalized", "The map of a finalized project cannot be changed")
    is_locked_by_other = project.is_locked and project.locked_by_id != user.pk and not project.has_expired_lock()
    if is_locked_by_other and not (user.is_staff or user.is_superuser):
        return refusal(status.HTTP_409_CONFLICT, "locked", "Project is locked by another user")
    return None


def save_map(project, user, content, base_revision):
    """Store `content` if `base_revision` is still the saved one. Returns the saved map, or None if it is not."""
    if base_revision == 0:
        _, written = BiodiversityMap.objects.defer("file").get_or_create(
            project=project, defaults={"file": content, "revision": 1, "updated_by": user}
        )
    else:
        written = BiodiversityMap.objects.filter(project=project, revision=base_revision).update(
            file=content, revision=F("revision") + 1, updated_by=user, updated_at=timezone.now()
        )
    saved = BiodiversityMap.objects.defer("file").filter(project=project, revision=base_revision + 1, updated_by=user)
    if not written:
        # Finds the user's own earlier save when they send it again because its response was lost.
        # Only then, because comparing sends the whole file to the database a second time.
        saved = saved.filter(file=content)
    return saved.first()


class BiodiversityMapBaseView(APIView):
    permission_classes = [IsAuthenticated]
    swagger_schema = None

    def initial(self, request, *args, **kwargs):
        # Before the login check: where the prototype is off, its addresses must not exist for anyone.
        if not settings.BIODIVERSITY_MAP_ENABLED:
            raise Http404
        super().initial(request, *args, **kwargs)


class BiodiversityMapView(BiodiversityMapBaseView):
    parser_classes = [MultiPartParser]

    def get(self, request, project_id):
        project = get_object_or_404(Project, pk=project_id)
        error = check_permission("view_project", request.user, project)
        if error:
            return error
        return Response(map_metadata(project))

    def put(self, request, project_id):
        project = get_object_or_404(Project, pk=project_id)
        error = check_permission("change_project", request.user, project)
        if error:
            return error

        serializer = SaveMapSerializer(data=request.data)
        if not serializer.is_valid():
            return refusal(status.HTTP_400_BAD_REQUEST, "invalid", "Send the map as `file` and the revision it is based on as `base_revision`")
        upload = serializer.validated_data["file"]
        if upload.size > MAX_FILE_BYTES:
            return refusal(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "too_large", "The map file is larger than 20 MB")
        content = upload.read()
        if not content.startswith(MAP_FILE_SIGNATURE):
            return refusal(status.HTTP_400_BAD_REQUEST, "not_a_map", "The file is not a biodiversity map")

        # Receiving the upload can take minutes, so the user's role and the project's state now are what count.
        # The row lock holds that state until the save commits: finalizing, other saves and deletion wait.
        # shortcut: deleting the owner's account, or the project in the admin, locks in the opposite order, so meeting a
        # save there can fail one of the two (rolled back, a retry works). Lock the project there too if this becomes permanent.
        with transaction.atomic():
            project = get_object_or_404(Project.objects.select_for_update(no_key=True), pk=project_id)
            error = check_permission("change_project", request.user, project) or project_state_refusal(project, request.user)
            if error:
                return error
            saved = save_map(project, request.user, content, serializer.validated_data["base_revision"])
            if saved is None:
                return refusal(status.HTTP_409_CONFLICT, "conflict", "Someone else saved the map first", current=map_metadata(project))
            return Response(MapMetadataSerializer(saved).data)


class BiodiversityMapFileView(BiodiversityMapBaseView):
    def get(self, request, project_id):
        project = get_object_or_404(Project, pk=project_id)
        error = check_permission("view_project", request.user, project)
        if error:
            return error
        saved = get_object_or_404(BiodiversityMap, project=project)
        return HttpResponse(bytes(saved.file), content_type="application/octet-stream", headers={"Cache-Control": "no-store"})
