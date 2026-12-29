from django.test import SimpleTestCase

from api.models import APIHealth
from api.serializers import APIStatusSerializer
from djangoexact import __version__


class APIStatusSerializerTests(SimpleTestCase):
    def test_reports_the_running_version(self):
        self.assertEqual(APIStatusSerializer(APIHealth()).data["version"], __version__)
