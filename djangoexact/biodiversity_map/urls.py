from django.urls import path

from . import views

urlpatterns = [
    path("<int:project_id>/", views.BiodiversityMapView.as_view(), name="biodiversity-map"),
    path("<int:project_id>/file/", views.BiodiversityMapFileView.as_view(), name="biodiversity-map-file"),
]
