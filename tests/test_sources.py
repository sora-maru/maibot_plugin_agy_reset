import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from agy_reset_core import service
from agy_reset_core.models import SourceStatus, Subscription
from agy_reset_core.sources import fetch, parse
from config import MonitorSettings


TWEET = "2137657618319728735"


def raw(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_status_history_and_incident_keys():
    meta = {}
    payload = raw({"last_reset": {"source": {"id": TWEET, "text": "Reset", "author": "google"}},
                   "stats": {"resets": 32}, "monitor": {"ok": True},
                   "pending_promises": [{"id": "notice", "title": "Soon"}],
                   "service_status": {"ok": False, "active_incidents": ["Outage", {"id": "api", "title": "API"}]}})
    reset, promise, outage, incident = parse("status", payload, meta)
    assert meta["stats"]["resets"] == 32 and meta["monitor"]["ok"]
    assert meta["pending_promises"] == [promise.dedup_key] and promise.kind == "promise"
    assert outage.dedup_key == parse("status", payload)[2].dedup_key
    assert len(outage.dedup_key.split(":")[1]) == 12 and incident.dedup_key == "incident:api"
    assert reset.author == "google" and reset.sources == ["geminireset"]
    records = [{"kind": kind, "summary": "test", "url": "https://twitter.com/google/status/" + TWEET}
               for kind in ("promise", "reset", "limit", "unknown")]
    events = parse("resets", raw({"data": records}))
    assert [item.kind for item in events] == ["promise", "reset", "limit"]
    assert all(item.dedup_key == reset.dedup_key == "x:" + TWEET for item in events)


@pytest.mark.parametrize("kind,expected", [("announced", "reset"), ("confirmed", "reset"), ("reset", "reset"),
                                           ("promise", "promise"), ("promised", "promise"), ("limit", "limit"),
                                           ("limit_change", "limit")])
def test_monitor_utf8(kind, expected):
    meta = {}
    record = {"id": TWEET, "kind": kind, "text": "🚀", "verification": {"ok": True}}
    event, = parse("monitor", raw({"events": [record], "monitor": {}, "webhook": {}, "classifier": {}}), meta)
    assert event.kind == expected and event.text == "🚀" and event.dedup_key == "x:" + TWEET
    assert event.verification["ok"] and set(meta) == {"monitor", "webhook", "classifier"}


@pytest.mark.parametrize("field", ["geminireset_status_url", "geminireset_resets_url", "antigravityreset_url", "proxy_url"])
def test_monitor_url_validation(field):
    invalid = ["file:///tmp/data", "ftp://host", "socks5://localhost:1080", "http://", "https:///path",
               "https://xn--a.example/api", "http://proxy.xn--a.example:3128",
               "http://:80", "https://host:99999", "http://bad..host", " https://host", "https://host ",
               "http://ho st", "http://host/\npath", "http://host/\x00", "https://host/\x7f", " "]
    if field != "proxy_url":
        invalid.append("")
    for value in invalid:
        with pytest.raises(ValidationError):
            MonitorSettings(**{field: value})
    for value in ["http://localhost:8080", "https://example.com/path?q=1", "http://[::1]:3128",
                  "https://例子.example/api", "https://xn--fsqu00a.example/api"]:
        assert getattr(MonitorSettings(**{field: value}), field) == value
    assert MonitorSettings(proxy_url="").proxy_url == ""


@pytest.mark.parametrize("field,url", [("proxy_url", "socks5://localhost"), ("antigravityreset_url", "file:///tmp/data"),
                                       ("proxy_url", "http://xn--a.example"), ("antigravityreset_url", "https://xn--a.example/api")])
def test_fetch_validates_before_request(field, url):
    settings = MonitorSettings().model_copy(update={field: url})
    session = Mock()
    status, events = asyncio.run(fetch(session, "monitor", settings))
    assert not status.ok and not events and "HTTP" in status.error
    session.get.assert_not_called()


def test_idna2008_monitor_and_proxy():
    valid = "https://xn--fa-hia.de/api"
    for field in ("geminireset_status_url", "geminireset_resets_url", "antigravityreset_url", "proxy_url"):
        assert getattr(MonitorSettings(**{field: valid}), field) == valid
        with pytest.raises(ValidationError):
            MonitorSettings(**{field: "https://xn--a.example/api"})


def http_session(response):
    session = Mock()
    session.get.return_value = AsyncMock()
    session.get.return_value.__aenter__.return_value = response
    return session


def test_http_proxy_and_response(plugin):
    async def chunks(size):
        data = raw({"events": [{"id": TWEET, "kind": "announced", "text": "🚀"}]}).ljust(65536)
        yield data[:30]
        yield data[30:]

    response = Mock(url="https://example.com/monitor", headers={"Content-Length": "65536"})
    response.content.iter_chunked.side_effect = chunks
    session = http_session(response)
    settings = plugin.config.monitor
    settings.max_response_bytes = 65536
    settings.proxy_url = "http://localhost:8080"
    status, events = asyncio.run(fetch(session, "monitor", settings))
    assert status.ok and status.last_success_at and status.event_count == 1 and events[0].text == "🚀"
    assert session.get.call_args.kwargs["proxy"] == settings.proxy_url
    assert session.get.call_args.args[0] == settings.antigravityreset_url
    assert session.get.call_args.kwargs["allow_redirects"] is True
    assert session.get.call_args.kwargs["max_redirects"] == 3
    response.content.iter_chunked.assert_called_once_with(65536)


@pytest.mark.parametrize("url,headers,reason", [
    ("file:///tmp/data", {}, "重定向"),
    ("https://example.com", {"Content-Length": "65537"}, "上限"),
])
def test_reject_before_body(url, headers, reason):
    response = Mock(url=url, headers=headers)
    status, events = asyncio.run(fetch(http_session(response), "monitor", MonitorSettings(max_response_bytes=65536)))
    assert not status.ok and not events and reason in status.error
    response.content.iter_chunked.assert_not_called()
    response.read.assert_not_called()


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "32"}])
def test_stream_limit_stops_immediately_without_baseline(plugin, headers):
    async def chunks(size):
        yield b'{"events":[]}'.ljust(65536)
        yield b" "
        pytest.fail("超限后不应读取下一块")

    settings = plugin.config.monitor
    settings.geminireset_enabled = False
    settings.max_response_bytes = 65536
    response = Mock(url=settings.antigravityreset_url, headers=headers)
    response.content.iter_chunked.side_effect = chunks
    report = asyncio.run(plugin.service.poll_once(http_session(response)))
    state = plugin.service.state
    status = state.sources["monitor"]
    assert not report["ok"] and not status.ok and "上限" in status.error
    assert not state.baselined_endpoints and not state.baseline_complete and not status.last_success_at
    response.read.assert_not_called()


def test_baseline_history_failure_recovery_and_order(plugin, monkeypatch):
    runner = plugin.service
    runner.subscribe(Subscription(stream_id="demo"))
    history = [{"id": str(index), "summary": f"history {index}", "kind": "reset"} for index in range(35)]

    async def fake(session, endpoint, settings):
        if endpoint != "resets" or not history:
            raise TimeoutError
        return SourceStatus(endpoint=endpoint, ok=True), parse(endpoint, raw({"data": history}))

    async def check():
        monkeypatch.setattr(service, "fetch", fake)
        saved = history.copy()
        history.clear()
        assert not (await runner.poll_once())["ok"] and not runner.state.baseline_complete
        history.extend(saved)
        assert (await runner.poll_once())["successes"] == 1
        assert runner.state.baseline_complete and len(runner.store.load().events) == 35
        assert not plugin.ctx.send.text.called and not plugin.ctx.llm.generate.called
        history.extend([{"id": str(day), "kind": "limit", "title": f"notice {day}", "posted_at": f"2026-12-{day}"}
                        for day in (29, 27, 28)])
        assert (await runner.poll_once())["new_count"] == 3
        await asyncio.gather(*runner.tasks)
        assert (await runner.poll_once())["new_count"] == 0
        assert [call.args[0].split("notice ")[1][:2] for call in plugin.ctx.send.text.await_args_list] == ["27", "28", "29"]
        await runner.close()

    asyncio.run(check())


def test_fast_source_not_blocked(plugin, monkeypatch):
    async def check():
        runner = plugin.service
        runner.settings.monitor.silent_baseline_on_first_run = False
        runner.subscribe(Subscription(stream_id="room"))
        delivered = asyncio.Event()
        plugin.ctx.send.text.side_effect = lambda *_: delivered.set() or True

        async def fake(session, endpoint, settings):
            if endpoint == "monitor":
                payload = {"events": [{"id": TWEET, "kind": "announced", "text": "fast"}]}
            elif endpoint == "resets":
                await delivered.wait()
                payload = {"data": [{"kind": "reset", "source": {"id": TWEET, "text": "slow"}, "plans": ["Pro"]}]}
            else:
                raise TimeoutError
            return SourceStatus(endpoint=endpoint, ok=True), parse(endpoint, raw(payload))

        monkeypatch.setattr(service, "fetch", fake)
        report = await asyncio.wait_for(runner.poll_once(), 2)
        assert report["successes"] == 2 and report["new_count"] == 1
        event = runner.state.events["x:" + TWEET]
        assert event.sources == ["antigravityreset", "geminireset"] and event.plans == ["Pro"]
        plugin.ctx.send.text.assert_awaited_once()
        plugin.ctx.llm.generate.assert_awaited_once()
        await runner.close()

    asyncio.run(check())
