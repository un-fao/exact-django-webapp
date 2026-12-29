from rest_framework import status
from rest_framework.test import APITestCase

from api.models import InputType


class InputTypeAccessTestCase(APITestCase):
    """Public Inputs pages read input types, with their units, without a login."""

    @classmethod
    def setUpTestData(cls):
        cls.input_type = InputType.objects.create(name="Access test input", unit="t N/yr")
        cls.detail_url = f"/api/input-types/{cls.input_type.pk}/"

    def test_anonymous_can_list_input_types_with_units(self):
        response = self.client.get("/api/input-types/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("t N/yr", [row["unit"] for row in response.data])

    def test_anonymous_can_retrieve_an_input_type(self):
        response = self.client.get(self.detail_url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["unit"], "t N/yr")
