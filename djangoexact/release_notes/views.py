from rest_framework import viewsets

from api.views import PublicViewSet

from .models import ReleaseNote
from .serializers import ReleaseNoteSerializer


class ReleaseNoteViewSet(viewsets.ReadOnlyModelViewSet, PublicViewSet):
    """
    What changed in each release, newest month first. Public; edited only in the Django admin.
    """

    # An expired token must not turn a public read into a 401.
    authentication_classes = []
    queryset = ReleaseNote.objects.prefetch_related("changes")
    serializer_class = ReleaseNoteSerializer
