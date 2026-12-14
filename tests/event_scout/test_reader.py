"""read_page 테스트. 네트워크 대신 httpx.MockTransport."""

from datetime import date

import httpx
import pytest

from restaurant_agent.features.event_scout import reader

ARTICLE = (
    "<html><head><meta charset='euc-kr'><title>상암 연말 공연</title>"
    "<meta property='article:published_time' content='2026-12-10'></head><body><article>"
    "<h1>상암 문화광장 연말 공연</h1>"
    + "<p>12월 24일 오후 6시 상암 문화광장에서 연말 공연이 열립니다. 인근 상권 방문객 증가가 예상됩니다.</p>"
    * 4
    + "</article></body></html>"
).encode("euc-kr")


@pytest.fixture
def no_dns(monkeypatch):
    """테스트용: 'internal.test' 만 내부망으로 취급."""

    def check(url):
        if "internal.test" in url:
            raise reader.PageBlocked("내부망 주소는 읽지 않음")

    monkeypatch.setattr(reader, "check_public_url", check)


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/admin", "http://10.0.0.5/", "http://[::1]/", "ftp://example.com/a"]
)
def test_blocks_non_public_urls(url):
    with pytest.raises(reader.PageBlocked):
        reader.check_public_url(url)


def test_naver_blog_rewrite():
    assert (
        reader.rewrite_url("https://blog.naver.com/abc/223456")
        == "https://m.blog.naver.com/abc/223456"
    )
    assert (
        reader.rewrite_url("https://blog.naver.com/PostView.naver?blogId=abc&logNo=1")
        == "https://m.blog.naver.com/abc/1"
    )
    assert reader.rewrite_url("https://news.example.com/1") == "https://news.example.com/1"


def test_reads_article_text_and_hints(no_dns):
    def handler(req):
        if req.url.path == "/old":
            return httpx.Response(301, headers={"location": "/news/1"})
        return httpx.Response(200, content=ARTICLE, headers={"content-type": "text/html"})

    page = reader.read_page(
        "https://news.example.com/old",
        reference=date(2026, 12, 15),
        client=_client(handler),
        check_robots=False,
    )
    assert page.final_url == "https://news.example.com/news/1"
    assert "연말 공연" in page.title
    assert page.published == "2026-12-10"
    assert "2026-12-24" in page.date_hints and "18:00" in page.time_hints
    assert not page.needs_browser


def test_redirect_to_internal_is_blocked(no_dns):
    def handler(req):
        return httpx.Response(302, headers={"location": "http://internal.test/secret"})

    with pytest.raises(reader.PageBlocked):
        reader.read_page(
            "https://a.example.com", date(2026, 12, 15), client=_client(handler), check_robots=False
        )


def test_non_html_rejected(no_dns):
    client = _client(
        lambda r: httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
    )
    with pytest.raises(reader.PageBlocked):
        reader.read_page(
            "https://a.example.com/x.pdf", date(2026, 12, 15), client=client, check_robots=False
        )


def test_robots_disallow(no_dns, monkeypatch):
    monkeypatch.setattr(reader, "robots_allows", lambda url: "/private" not in url)
    client = _client(
        lambda r: httpx.Response(200, content=ARTICLE, headers={"content-type": "text/html"})
    )
    with pytest.raises(reader.PageBlocked, match="robots"):
        reader.read_page("https://a.example.com/private/1", date(2026, 12, 15), client=client)


def test_js_only_page_flags_browser(no_dns):
    html = b"<html><body><div id='app'></div><script>render()</script></body></html>"
    client = _client(
        lambda r: httpx.Response(200, content=html, headers={"content-type": "text/html"})
    )
    page = reader.read_page(
        "https://spa.example.com", date(2026, 12, 15), client=client, check_robots=False
    )
    assert page.needs_browser


def test_tool_returns_error_instead_of_raising(monkeypatch):
    from restaurant_agent.features.event_scout import tools as T

    monkeypatch.setenv("AGENT_TODAY", "2026-12-15")
    out = T.read_page.invoke({"url": "http://127.0.0.1/admin"})
    assert "error" in out and "내부망" in out["error"]
