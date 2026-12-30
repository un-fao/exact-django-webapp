import blog.views as views
from django.urls import path, re_path

urlpatterns = [
    path("ui/", views.home, name="home"),
    re_path(r"^ui/(?P<slug>[\w-]+)/$", views.post_detail, name="post_detail"),
]
