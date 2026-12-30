import blog.views as views
from django.urls import path, re_path

urlpatterns = [
    path("ui/", views.home, name="home"),
    # path("<slug:slug>/", views.post_detail, name="post_detail"),
    re_path(r"^ui/(?P<slug>[\w-]+)/$", views.post_detail, name="post_detail"),
]
