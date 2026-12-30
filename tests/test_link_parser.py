import unittest

from src.link_parser import extract_aweme_id, normalize_url


SAMPLE_ID = "7381234567890123456"


class LinkParserTests(unittest.TestCase):
    def test_extracts_from_standard_and_note_links(self):
        text = f"看看这个作品 https://www.douyin.com/video/{SAMPLE_ID}?from=share 很好看"
        self.assertEqual(extract_aweme_id(text), SAMPLE_ID)
        note_text = f"https://www.douyin.com/note/{SAMPLE_ID}"
        self.assertEqual(extract_aweme_id(note_text), SAMPLE_ID)
        schemeless = f"www.douyin.com/video/{SAMPLE_ID}"
        self.assertEqual(extract_aweme_id(schemeless), SAMPLE_ID)

    def test_resolves_alphanumeric_short_link_without_network(self):
        calls = []

        def resolver(url):
            calls.append(url)
            return {
                "url": f"https://www.iesdouyin.com/share/video/{SAMPLE_ID}/?region=CN",
                "text": "",
            }

        share_text = "复制打开抖音 https://v.douyin.com/AbC_123/ 看视频"
        self.assertEqual(extract_aweme_id(share_text, resolver=resolver), SAMPLE_ID)
        self.assertEqual(calls, ["https://v.douyin.com/AbC_123/"])

    def test_accepts_numeric_short_link_without_network(self):
        text = f"https://v.douyin.com/{SAMPLE_ID}/"
        self.assertEqual(extract_aweme_id(text), SAMPLE_ID)

    def test_accepts_labeled_or_bare_id_in_plain_text(self):
        self.assertEqual(extract_aweme_id(f"作品ID：{SAMPLE_ID}"), SAMPLE_ID)
        self.assertEqual(extract_aweme_id(f"  {SAMPLE_ID}\n"), SAMPLE_ID)
        self.assertEqual(extract_aweme_id(f"这个视频是 {SAMPLE_ID} 的分享"), SAMPLE_ID)

    def test_normalizes_to_standard_url_without_query_or_share_host(self):
        text = f"https://www.douyin.com/note/{SAMPLE_ID}?foo=bar&share_token=x"
        self.assertEqual(
            normalize_url(text), f"https://www.douyin.com/video/{SAMPLE_ID}"
        )

    def test_invalid_input_returns_structured_errors(self):
        invalid = extract_aweme_id("没有抖音链接")
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["error_type"], "invalid_url")

        failed_resolver = lambda _: (_ for _ in ()).throw(RuntimeError("fixture failed"))
        unresolved = normalize_url(
            "https://v.douyin.com/Broken/", resolver=failed_resolver
        )
        self.assertFalse(unresolved["ok"])
        self.assertEqual(unresolved["error_type"], "resolve_error")


if __name__ == "__main__":
    unittest.main()
