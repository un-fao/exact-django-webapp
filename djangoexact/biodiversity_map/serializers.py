from rest_framework import serializers

from api.models import CustomUser

from .models import BiodiversityMap


class MapEditorSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomUser
        fields = ["id", "first_name", "last_name", "email"]


class MapMetadataSerializer(serializers.ModelSerializer):
    updated_by = MapEditorSerializer(read_only=True)

    class Meta:
        model = BiodiversityMap
        fields = ["revision", "updated_at", "updated_by"]


class SaveMapSerializer(serializers.Serializer):
    file = serializers.FileField(allow_empty_file=True)
    base_revision = serializers.IntegerField(min_value=0)
