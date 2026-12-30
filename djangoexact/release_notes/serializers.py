from rest_framework import serializers

from .models import Change, ReleaseNote


# Not ChangeSerializer: api has one, and Swagger refuses two serializers with one name.
class ReleaseNoteChangeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Change
        fields = ["id", "kind", "text"]


class ReleaseNoteSerializer(serializers.ModelSerializer):
    changes = ReleaseNoteChangeSerializer(many=True, read_only=True)

    class Meta:
        model = ReleaseNote
        fields = ["id", "month", "summary", "changes"]
