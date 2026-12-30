from django.test import TestCase
from rest_framework.test import APIClient

from api.models import CustomUser
from blog.models import Post


class BlogRoutesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = CustomUser.objects.create_user(email="member@example.com", password="unused")
        cls.post = Post.objects.create(title="11/2026", content="<ul><li>Fixed a bug</li></ul>", author=cls.user)

    def test_posts_api_is_gone_for_signed_in_users(self):
        client = APIClient()
        client.force_authenticate(self.user)
        payload = {"title": "12/2026", "content": "<script></script>"}

        for url in ("/api/blog/posts/", f"/api/blog/posts/{self.post.pk}/"):
            for method in ("get", "post", "put", "patch", "delete"):
                with self.subTest(url=url, method=method):
                    response = getattr(client, method)(url, payload if method != "get" else None)
                    self.assertEqual(response.status_code, 404)

        self.assertEqual(list(Post.objects.values_list("title", flat=True)), ["11/2026"])

    def test_public_pages_still_work(self):
        for url in ("/api/blog/ui/", "/api/blog/ui/11-2026/"):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), "11/2026")
