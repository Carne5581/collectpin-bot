"""Offline simulations through the same bot.main() as Actions. No live endpoints."""
import contextlib
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import time
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {}, clear=True):
    import bot
import scout_queue as sq


def entry(i, title="GTA VI hidden garage location", url=None, **extra):
    return NS(id=i, title=title, link=url or "https://example.test/" + i,
              summary="A hidden garage is visible.", published_parsed=(2026, 12, 19, 12, 0, 0),
              **extra)


class FakeProvider:
    def __init__(self, models):
        self.ids = models
        self.calls = []
        self.outcomes = []
        self.models = NS(list=lambda: NS(data=[NS(id=m) for m in self.ids]))
        self.chat = NS(completions=NS(create=self.create))

    def create(self, **kw):
        self.calls.append((bot.AI_LANE, kw["model"]))
        outcome = self.outcomes.pop(0) if self.outcomes else (
            {"is_candidate": False} if bot.AI_LANE == "sbor" else {"is_news": False})
        if isinstance(outcome, Exception):
            raise outcome
        return NS(choices=[NS(message=NS(content=json.dumps(outcome)))])


def error(code):
    exc = RuntimeError(f"simulated provider HTTP {code}")
    exc.status_code = code
    return exc


class Cycle(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        temp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(contextlib.chdir(temp))
        stack.enter_context(patch.dict(os.environ, {"MODE": "obychnyy"}, clear=True))
        self.wire = stack.enter_context(patch("socket.socket.connect",
                                                side_effect=AssertionError("network forbidden")))
        self.addCleanup(lambda: self.assertEqual(self.wire.call_count, 0))
        self.feeds, self.sent, self.fetches = {}, [], []
        self.accept = True
        self.models = ["m1", "m2", "m3"]
        self.api = FakeProvider(self.models)
        self.news = [dict(name="News", url="https://news.test")]
        self.sources = [dict(name="Game", url="https://example.test")]
        self.extra = []
        self.client_opts = []
        self.reports = []

    def boot(self, mode="obychnyy", key="fake-local-only", exitcode=0):
        with patch.dict(os.environ, {"MODE": mode, "COLLECTPIN_QUEUE_BACKEND": "lifecycle"}):
            importlib.reload(bot)
            def groq(**opts):
                self.client_opts.append(opts)
                return self.api
            def feeds(source, **kw):
                self.fetches.append(source["name"])
                return NS(entries=self.feeds.get(source["name"], [])), None
            def send(rows):
                self.sent.append(rows)
                return self.accept
            with contextlib.ExitStack() as st:
                for name, value in dict(GROQ_API_KEY=key, GROQ_MODELS=self.models[:],
                    SOURCES=self.sources+self.extra, NEWS_SOURCES=self.news,
                    NEWS_WEBHOOK_URL="https://no-network.invalid", Groq=groq,
                    fetch_feed=feeds, zagolovki_v_gazete=lambda: [], send_to_sheet=send,
                    send_news=lambda rows: self.accept).items():
                    st.enter_context(patch.object(bot, name, value))
                st.enter_context(patch.object(time, "sleep", lambda _: None))
                st.enter_context(contextlib.redirect_stdout(io.StringIO()))
                if exitcode:
                    with self.assertRaises(SystemExit) as exc: bot.main()
                    self.assertEqual(exc.exception.code, exitcode)
                else:
                    bot.main()
            self.reports.append(Path("README.md").read_text())

    def test_scarce_calls_priority_rotates_2_to_1_and_budget_is_shared(self):
        # Each synthetic topic must be distinct across all three runs, so the real
        # news syndication filter does not conflate an old example with a new one.
        words = "Albatross Paprika Scrimshaw Wetsuit Quartz Bungalow Fuchsia Kiln Jukebox Warthog Zebra Drizzle Mandarin Fjord".split()
        for turn, (first, sbor, news) in enumerate([("sbor",4,8),("sbor",4,8),("news",8,4)]):
            self.feeds["News"] = [entry(f"news{turn}{i}", "GTA 6 " + hashlib.sha256(f"{w}{turn}".encode()).hexdigest()[:48]) for i,w in enumerate(words)]
            self.feeds["Game"] = [entry(f"car{turn}{i}") for i in range(20)]
            self.api.calls.clear()
            self.boot()
            self.assertEqual(self.api.calls[0][0], first)
            self.assertEqual([x[0] for x in self.api.calls].count("sbor"), sbor)
            self.assertEqual([x[0] for x in self.api.calls].count("news"), news)
            self.assertEqual(len(self.api.calls), 12)
            self.assertEqual(self.client_opts[-1]["max_retries"],0)
        self.assertIn("общий предел 12", self.reports[-1])

    def test_all_limits_one_try_per_model_no_false_seen_and_no_repeat_storm(self):
        self.feeds["Game"] = [entry(str(i)) for i in range(20)]
        self.api.outcomes = [error(429), error(404), error(503)]
        self.boot(exitcode=1)
        self.assertEqual(len(self.api.calls),3)
        self.assertEqual(set(json.loads(Path(bot.LOG_FILE).read_text())),set())
        self.assertEqual(len(sq.read_state()["pending"]),20)
        for word in ("лимит", "модель недоступна", "временная ошибка провайдера"):
            self.assertIn(word, self.reports[-1])
        self.assertNotIn("все модели упёрлись", self.reports[-1])
        # Feed window already rolled out, pending references survive; no AI request.
        self.feeds.clear()
        self.boot()
        self.assertEqual(len(self.api.calls),3)
        self.assertIn("вне текущих лент: 20", self.reports[-1])

    def test_retry_ready_after_feed_expires_no_second_model_call_or_duplicate_url(self):
        self.feeds["Game"] = [entry("alt1",url="https://example.test/item#rss"),
                              entry("alt2",url="https://example.test/item?utm_source=x")]
        self.api.outcomes = [dict(is_candidate=True,game="GTA 6",name="Test garage",
                                  category="транспорт",evidence="hidden garage",region="",
                                  coord_x="",coord_y="")]
        self.accept = False
        self.boot(exitcode=1)
        self.assertEqual(len(self.sent[0]),1)
        self.assertEqual(len(self.api.calls),1)
        self.assertTrue(next(iter(sq.read_state()["pending"].values()))["ready"])
        self.assertEqual(json.loads(Path(bot.LOG_FILE).read_text()),[])
        self.accept=True
        self.feeds["Game"]=[]
        self.boot()
        self.assertEqual(self.sent[0],self.sent[1])
        self.assertEqual(len(self.api.calls),1)
        self.assertEqual(set(json.loads(Path(bot.LOG_FILE).read_text())),{"alt1","alt2"})
        self.feeds["Game"]=[entry("alt3",url="https://example.test/item")]
        self.boot()
        self.assertEqual(len(self.sent),2)
        self.assertEqual(len(sq.read_state()["pending"]),0)

    def test_guides_are_review_only_without_quota_or_key(self):
        self.extra=[dict(name="Author",url="https://rarethief.com/feed/",guide_host="rarethief.com"),
                    dict(name="Video",url="https://www.youtube.com/feeds/videos.xml",yt="@PowerPyx")]
        self.feeds["Author"]=[entry("r","GTA VI Hardtop Pfister Comet S2 Location","https://rarethief.com/gta-vi-hardtop-pfister-comet-s2-location/")]
        v="abcdefghijk"
        self.feeds["Video"]=[entry(v,"GTA VI: Where to find a car","https://www.youtube.com/watch?v="+v,yt_videoid=v)]
        self.boot(key=None,exitcode=1)
        self.assertEqual(len(self.api.calls),0)
        self.assertEqual(len(self.sent[0]),2)
        for r in self.sent[0]:
            self.assertEqual((r["coord_x"],r["coord_y"],r["status"]),("","","новое"))
        self.assertIn("без ИИ: 2", self.reports[-1])

    def test_repeated_failed_delivery_backs_off_without_forgetting(self):
        self.feeds["Game"]=[entry("one")]
        self.api.outcomes=[{"is_candidate":True,"game":"GTA VI","name":"Garage","evidence":"hidden garage"}]
        self.accept=False
        self.boot(exitcode=1)
        self.feeds["Game"]=[]
        self.boot(exitcode=1)
        self.boot()  # third turn: second failure introduced a two-turn backoff
        self.assertEqual(len(self.sent),2)
        self.accept=True
        self.boot()
        self.assertEqual(len(self.sent),3)
        self.assertEqual(len(self.api.calls),1)
        self.assertFalse(sq.read_state()["pending"])

    def test_direct_video_replays_after_ingest_checkpoint_and_empty_feed(self):
        v="abcdefghijk"
        p=dict(id=v, yt_handle="@PowerPyx", yt_id=v, guide_host=None,
               published=bot.datetime.now(bot.timezone.utc),
               link="https://www.youtube.com/watch?v="+v,title="GTA VI car locations",
               text="A streamed walkthrough.",istochnik="PowerPyx video feed",image_url="")
        state=sq.read_state()
        state["turn"]=1
        sq.ingest(state,[p],bot.KEYWORDS,bot.guide_candidate,set())
        sq.checkpoint(state)  # reconstruct a crash just before the classification pass
        self.feeds["Game"]=[]
        self.boot()
        self.assertEqual(len(self.api.calls),0)
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.sent[0][0]["source_url"],p["link"])
        self.assertEqual(self.sent[0][0]["status"],"новое")
        self.assertFalse(sq.read_state()["pending"])

    def test_long_outage_drains_bounded_lifecycle_batches(self):
        state=sq.read_state()
        posts=[dict(id=str(i), yt_handle="@PowerPyx", yt_id=f"{i:011}",
                    guide_host=None, published=bot.datetime.now(bot.timezone.utc),
                    link="https://www.youtube.com/watch?v="+f"{i:011}",
                    title=f"GTA VI car {i} location",text="A streamed walkthrough.",
                    istochnik="PowerPyx video feed",image_url="") for i in range(101)]
        sq.ingest(state,posts,bot.KEYWORDS,bot.guide_candidate,set())
        sq.checkpoint(state)
        for turn, n in enumerate((50,50,1),start=1):
            self.boot()
            self.assertEqual(len(self.sent[-1]),n)
            self.assertEqual(len(self.sent),turn)
        self.assertEqual(len({r["source_url"] for batch in self.sent for r in batch}),101)
        self.assertFalse(sq.read_state()["pending"])
        self.assertEqual(len(self.api.calls),0)

    def test_scheduled_channel_resolution_keeps_bounded_recovery(self):
        src=dict(name="Video",url="https://www.youtube.com/feeds/videos.xml?channel_id=old",yt="@TGG")
        fresh="UC"+"a"*22
        result=NS(entries=["entry"])
        with patch.object(bot,"youtube_id_po_imeni",return_value=fresh) as resolver, \
                patch.object(bot,"_fetch_feed",side_effect=[(None,"ответ 404 — адрес ленты не найден"),(result,None)]) as fetch:
            self.assertEqual(bot.fetch_feed(src,1),(result,None))
            self.assertEqual(fetch.call_count,2)
            self.assertEqual(fetch.call_args.args[0]["url"],src["url"].replace("old",fresh))
            self.assertEqual([x.args[1] for x in fetch.call_args_list],[1,1])
            resolver.assert_called_once_with("@TGG")
        for reason in ("ответ 429","ответ 503","сбой связи"):
            with patch.object(bot,"youtube_id_po_imeni") as resolver, \
                    patch.object(bot,"_fetch_feed",return_value=(None,reason)) as fetch:
                self.assertEqual(bot.fetch_feed(src,1),(None,reason))
                resolver.assert_not_called()
                self.assertEqual(fetch.call_count,1)
        same=dict(src,url=src["url"].replace("old",fresh))
        with patch.object(bot,"youtube_id_po_imeni",return_value=fresh), \
                patch.object(bot,"_fetch_feed",return_value=(None,"ответ 404")) as fetch:
            self.assertIsNone(bot.fetch_feed(same,1)[0])
            self.assertEqual(fetch.call_count,1)

    def test_false_video_leads_do_not_bypass_classification(self):
        p=dict(yt_handle="@PowerPyx",yt_id="abcdefghijk",published=bot.datetime.now(bot.timezone.utc),
               link="https://www.youtube.com/watch?v=abcdefghijk",title="GTA VI vehicle locations")
        for change in (dict(title="GTA Online locations"), dict(title="GTA VI leaks about locations"),
                       dict(title="GTA VI vs GTA 5 real-life locations"),dict(yt_handle="@Other"),
                       dict(yt_id="abcdefghijx"),dict(link="https://evil.test/watch?v=abcdefghijk"),
                       dict(title="GTA VI gone fishing walkthrough"),dict(published=None)):
            with self.subTest(change=change):
                self.assertIsNone(bot.direct_video_reference(dict(p,**change)))

    def test_news_only_does_not_create_or_advance_scout_state(self):
        self.feeds["News"]=[entry("n1","GTA 6 Test")]
        self.boot("novosti")
        self.assertEqual(self.fetches,["News"])
        self.assertFalse(sq.STATE_FILE.exists())
        self.assertEqual(self.api.calls,[("news","m1")])

    def test_bad_output_is_deferred_and_corrupt_state_not_replaced(self):
        self.feeds["Game"]=[entry("r")]
        self.api.outcomes=[{"is_candidate":"false"}]
        self.boot()
        self.assertNotIn("r",json.loads(Path(bot.LOG_FILE).read_text()))
        self.assertEqual(len(sq.read_state()["pending"]),1)
        sq.STATE_FILE.write_text("{bad")
        with self.assertRaises(ValueError):
            self.boot()
        self.assertEqual(sq.STATE_FILE.read_text(),"{bad")

    def test_exact_quote_and_coordinates_required(self):
        self.feeds["Game"]=[entry("valid"),entry("invalid")]
        self.api.outcomes=[{"is_candidate":True,"game":"GTA VI","name":"Garage","evidence":"hidden garage",
                            "coord_x":"42","coord_y":"88"},
                           {"is_candidate":True,"game":"GTA 6","name":"Garage","evidence":"invented testimony"}]
        self.boot()
        self.assertEqual(len(self.sent[0]), 1)
        self.assertEqual((self.sent[0][0]["coord_x"], self.sent[0][0]["coord_y"]), ("",""))
        self.assertEqual(len(sq.read_state()["pending"]),1)

    def test_webhook_acknowledgement_partial_does_not_clear_batch(self):
        with patch.object(bot, "WEBHOOK_URL", "https://test.invalid"), patch.object(bot,"WEBHOOK_KEY","fake"):
            receipts = [
                ({"status":"success","dobavleno":1,"propuscheno":1},True),
                ({"status":"success","dobavleno":0,"propuscheno":2},True),
                ({"status":"success","dobavleno":0,"propuscheno":1},False),
                ({"status":"success"},False),
                ({"status":"success","dobavleno":"1","propuscheno":1},False),
                ({"status":"success","dobavleno":True,"propuscheno":1},False),
                ({"status":"success","dobavleno":-1,"propuscheno":3},False),
                ({"status":"success","dobavleno":0},False),
                ([],False),
            ]
            for payload, ok in receipts:
                with self.subTest(payload=payload):
                    response=NS(status_code=200,json=lambda:payload)
                    with patch.object(bot.requests,"post",return_value=response), contextlib.redirect_stdout(io.StringIO()):
                        self.assertIs(bot.send_to_sheet([{"source_url":"a"},{"source_url":"b"}]), ok)

    def test_same_seven_successful_calls_now_reach_both_lanes(self):
        self.feeds["Game"] = [entry("one")]
        self.feeds["News"] = [entry("n"+str(i),"GTA 6 "+hashlib.sha256(str(i).encode()).hexdigest()[:48]) for i in range(14)]
        # First of seven available answers has actual evidence in the feed.
        self.api.outcomes=[{"is_candidate":True,"game":"GTA 6","name":"Garage","evidence":"hidden garage"}]
        self.api.outcomes += [{"is_news":False} for _ in range(6)] + [error(429) for _ in range(3)]
        self.boot()
        self.assertEqual(self.api.calls[0][0],"sbor")
        self.assertEqual(len(self.sent),1)
        self.assertEqual(bot.OTCHET["ii_ok"],7)
        self.assertEqual(len(self.api.calls),10)

    def test_auth_failure_does_not_try_other_models(self):
        self.feeds["Game"]=[entry("a"),entry("b")]
        self.api.outcomes=[error(401)]
        self.boot(exitcode=1)
        self.assertEqual(len(self.api.calls),1)

    def test_wrong_game_never_queued_and_no_unconfigured_model_selected(self):
        self.api.ids = list(self.models) + ["vendor-unconfigured"]
        self.api.outcomes = [error(429), error(429), error(429)]
        self.feeds["Game"] = [entry("y")]
        self.boot(exitcode=1)
        self.assertNotIn("vendor-unconfigured", [m for _, m in self.api.calls])
        self.feeds["Game"]=[entry("x")]
        self.api.outcomes=[{"is_candidate":True,"game":"GTA 5","name":"wrong game"}]
        self.boot()
        self.assertFalse(self.sent)
        self.assertIn("x", json.loads(Path(bot.LOG_FILE).read_text()))

if __name__ == "__main__":
    unittest.main()
