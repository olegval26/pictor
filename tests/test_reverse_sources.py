import asyncio
from io import BytesIO
import unittest
from unittest.mock import patch

import httpx
from PIL import Image, PngImagePlugin

import pictor_reverse as reverse


def png(has_metadata=False):
    image = Image.new("RGB", (100, 100), "red")
    buffer = BytesIO()
    metadata = PngImagePlugin.PngInfo()
    if has_metadata:
        metadata.add_text("secret", "DO-NOT-UPLOAD-METADATA")
    image.save(buffer, "PNG", pnginfo=metadata)
    return buffer.getvalue()


def match(score, *links):
    return {"score": score, "backlinks": [{"backlink": link} for link in links]}


def response(*matches):
    return httpx.Response(200, json={"code": 200, "results": {"matches": list(matches)}})


class ReverseTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_endpoint_auth_and_clean_jpeg_with_deduplication(self):
        async def handler(request):
            self.assertEqual(str(request.url), reverse.SEARCH_ENDPOINT)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["x-api-key"], "test-key")
            body = await request.aread()
            self.assertIn(b'name="image_upload"; filename="image.jpg"', body)
            self.assertIn(b"Content-Type: image/jpeg", body)
            self.assertNotIn(b"DO-NOT-UPLOAD-METADATA", body)
            return response(
                match(72, "https://low-score.com/wrong"),
                match(95, "https://user:pass@example.com/invalid", "https://files.news.co.uk/page",
                      "https://www.news.co.uk/other", "https://1.1.1.1/", "https://localhost.local/a"),
                match(93, "http://insecure.com/", "https://safe.com:42/", "https://safe.com/page#photo",
                      "https://safe.net/", "https://fourth.org/"),
                match("NaN", "https://nan.net/"),
            )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            links = await reverse.find_image_sources(client, "test-key", png(True))
        self.assertEqual(links, ("https://files.news.co.uk/page", "https://safe.com/page", "https://safe.net/"))

    async def test_bad_image_or_key_never_reaches_network(self):
        def handler(request):
            self.fail("unexpected network request")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for key, data in (("", png()), ("bad\nkey", png()), ("key", b""), ("key", b"not an image"),
                              ("key", b"x" * (reverse.MAX_IMAGE_BYTES + 1))):
                with self.subTest(key=repr(key), size=len(data)), self.assertRaises(reverse.ReverseSearchError):
                    await reverse.find_image_sources(client, key, data)

    async def test_redirect_is_never_followed_even_if_client_allows_it(self):
        count = 0

        def handler(request):
            nonlocal count
            count += 1
            return httpx.Response(307, headers={"Location": "https://unexpected.com/"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            with self.assertRaises(reverse.ReverseSearchError):
                await reverse.find_image_sources(client, "key", png())
        self.assertEqual(count, 1)

    async def test_successful_no_matches_is_distinct_from_provider_failure(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response())) as client:
            self.assertEqual(await reverse.find_image_sources(client, "key", png()), ())
        for reply in (
            httpx.Response(200, json={"code": 403, "messages": ["private detail"]}),
            httpx.Response(200, content=b"x" * (reverse.MAX_RESPONSE_BYTES + 1)),
            httpx.Response(200, content=b"not JSON"),
        ):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: reply)) as client:
                with self.assertRaises(reverse.ReverseSearchError) as error:
                    await reverse.find_image_sources(client, "key", png())
                self.assertNotIn("private detail", str(error.exception))

    async def test_total_deadline_is_enforced(self):
        entered = asyncio.Event()
        async def handler(request):
            entered.set()
            await asyncio.Event().wait()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with patch.object(reverse, "TOTAL_TIMEOUT", 0.1), self.assertRaises(reverse.ReverseSearchError):
                await reverse.find_image_sources(client, "key", png())
        self.assertTrue(entered.is_set())
