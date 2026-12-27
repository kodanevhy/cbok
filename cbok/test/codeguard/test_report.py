import unittest
from html.parser import HTMLParser

from cbok.codeguard import report


def change(kind="direct"):
    return dict(kind=kind, path="old.py", new_path="new.py", line=13, code="grow()",
                commit="c" * 40, subject="Reserve header", message="Resolves: TEST-42",
                function="resize", count=1, context="13 grow()",
                diff="@@ -13 +13 @@\n-grow()\n+grow(skip=True)")


def mr(iid=7, **values):
    item = dict(project="team/runtime", iid=iid, title="Resize disk", author="alex",
                target_branch="main", web_url=f"https://git.test/team/runtime/-/merge_requests/{iid}",
                base="b" * 40, head="a" * 40, updated_at="2026-01-03T10:00:00+08:00",
                is_new=True, hits=[change()])
    return {**item, **values}


def page(items, **values):
    data = dict(mode="live", generated_at="2026-01-03T11:00:00+08:00", user="sam",
                projects=["team/runtime"], total=len(items), skipped=0, warnings=[],
                items=items, jira_url="https://jira.test/")
    return report.render({**data, **values})


def decision(verdict, reason):
    return dict(verdict=verdict, reason=reason, hit=0, evidence="", history="保留头部",
                impact="检查扩容条件", checks=["校验容量"])


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class ReportTest(unittest.TestCase):
    def test_scan_shows_new_and_reused_counts_together_even_without_new_calls(self):
        report_html = page([], ai_analyzed=0, ai_reused=7)
        self.assertIn("AI 本轮新分析 0 个，复用 7 个", report_html)
        for kwargs in ({}, {"ai_reused": 7}, {"ai_analyzed": 0},
                       {"ai_analyzed": True, "ai_reused": 7}, {"ai_analyzed": 0, "ai_reused": "7"}):
            self.assertNotIn("AI 本轮", page([], **kwargs))

    def test_feedback_uses_persisted_review_id_and_shows_current_status_in_chinese(self):
        for verdict, status, label in (("review", "confirmed", "已确认问题"),
                                       ("uncertain", "false-positive", "误报"),
                                       ("clear", "fixed", "已修复")):
            item = mr(7, review_id=42, ai=decision(verdict, "分析结果"), feedback=status)
            report_html = page([item], ai_mode=True)
            self.assertIn(f"评审 #42 · {label}", report_html)
            self.assertIn(f"cbok codeguard feedback 42 {status}", report_html)
            self.assertNotIn("cbok codeguard feedback 7 ", report_html)
        fresh = mr(review_id=42, ai=decision("review", "需要核对"))
        self.assertIn("评审 #42", page([fresh]))
        self.assertNotIn("<script>", page([{**fresh, "feedback": "<script>"}]))

    def test_feedback_requires_valid_id_and_successful_verdict(self):
        ai = decision("review", "可能回归")
        items = [mr(review_id=value, ai=ai) for value in (None, 0, -1, True, "42")]
        items.extend([mr(review_id=42), mr(review_id=42, ai=ai, ai_error="分析失败"),
                      mr(review_id=42, ai=decision("unknown", "未知"))])
        report_html = page(items, ai_mode=True)
        self.assertNotIn("评审 #", report_html)
        self.assertNotIn("cbok codeguard feedback", report_html)

    def test_ai_mode_defaults_to_concrete_issues_even_for_indirect_hits(self):
        items = [mr(1, ai=decision("clear", "保留了头部空间")),
                 mr(2, ai=decision("uncertain", "缺少外层调用")),
                 mr(3, hits=[change("related")], ai=decision("review", "提前返回"))]
        html = page(items, ai_mode=True)
        tags = Tags(html).tags
        selected = [a["id"] for t, a in tags if t == "input" and "checked" in a]
        groups = [a["data-group"] for t, a in tags if t == "article"]
        self.assertEqual(selected, ["review"])
        self.assertEqual(groups, ["review", "uncertain", "clear"])
        self.assertIn("缺少外层调用", html)
        self.assertIn("保留了头部空间", html)
        self.assertNotIn("暂未发现需要你看的具体问题", html)

    def test_ai_mode_pending_and_failures_do_not_imply_a_clean_review(self):
        items = [mr(1), mr(2, ai_error="模型超时"),
                 mr(3, ai={"history": "旧版分析", "impact": "待核对", "checks": []}),
                 mr(4, ai=decision("clear", "保留了头部空间")), mr(5, ai=decision("unknown", "其他"))]
        html = page(items, ai_mode=True, warnings=["基线缺失"])
        groups = [a["data-group"] for t, a in Tags(html).tags if t == "article"]
        self.assertEqual(groups.count("uncertain"), 4)
        self.assertEqual(groups.count("clear"), 1)
        self.assertIn("暂未发现需要你看的具体问题", html)
        self.assertIn("4 个 MR 待确认", html)
        self.assertIn("模型超时", html)
        self.assertIn("基线缺失", html)
        self.assertIn("0 个 MR 待确认", page([], ai_mode=True))

    def test_failed_ai_scan_has_no_all_clear_message_or_stale_verdict(self):
        failed = page([], ai_mode=True, warnings=["仓库不可用"])
        self.assertIn("扫描未完成，暂时无法确认结果", failed)
        self.assertNotIn("暂未发现需要你看的具体问题", failed)
        stale = page([mr(ai=decision("review", "过期结论"), ai_error="模型超时")], ai_mode=True)
        self.assertIn("1 个 MR 待确认", stale)
        self.assertNotIn("过期结论", stale)

    def test_partial_ai_metadata_keeps_git_evidence_visible(self):
        html = page([mr(ai={"reason": "历史记录缺失"})], ai_mode=True)
        self.assertIn("1 个 MR 待确认", html)
        self.assertIn("历史记录缺失", html)
        self.assertIn("-grow()", html)

    def test_review_points_to_original_hit_index_before_sorting_and_escapes_evidence(self):
        old = {**change("related"), "path": "helper.py", "line": 89}
        ai = dict(verdict="review", reason="提前返回 <risk>", hit=1, evidence="+return <T>",
                  history="历史逻辑", impact="跳过扩容", checks=["检查虚拟容量"])
        html = page([mr(hits=[old, change()], ai=ai)], ai_mode=True)
        before = html.partition("历史逻辑")[0]
        self.assertIn("提前返回 &lt;risk&gt;", before)
        self.assertIn("helper.py:89", before)
        self.assertIn("+return &lt;T&gt;", before)
        self.assertNotIn("old.py:13", before)
        self.assertIn("检查虚拟容量", html)
        ai.update(hit=0, evidence="")
        no_location = page([mr(ai=ai)], ai_mode=True).partition("历史逻辑")[0]
        self.assertNotIn("old.py:13", no_location)

    def test_highest_priority_per_mr_keeps_mixed_matches_in_one_card(self):
        html = page([mr(2, hits=[change("link")]), mr(3, hits=[change("related")]),
                     mr(4, hits=[change("related"), change()])])
        groups = [attrs["data-group"] for tag, attrs in Tags(html).tags if tag == "article"]
        self.assertEqual(groups, ["direct", "related", "related"])
        self.assertLess(html.index("!4"), html.index("!3"))
        self.assertLess(html.index("!3"), html.index("!2"))
        self.assertIn("符号链接", html)

    def test_replay_links_review_to_prior_decision_and_diff(self):
        item = mr(ai=dict(history="保留头部", impact="改变跳过条件", checks=["验证容量不足"]))
        html = page([item], mode="replay")
        urls = [attrs["href"] for tag, attrs in Tags(html).tags if tag == "a"]
        self.assertIn(item["web_url"], urls)
        self.assertIn("https://git.test/team/runtime/-/commit/" + "c" * 40, urls)
        self.assertIn("https://jira.test/browse/TEST-42", urls)
        for expected in ["历史回放", "保留头部", "改变跳过条件", "验证容量不足", "old.py:13",
                         "new.py", "Reserve header", "13 grow()", "-grow()", "+grow(skip=True)"]:
            self.assertIn(expected, html)

    def test_partial_scan_does_not_claim_an_empty_inbox(self):
        self.assertIn("没有命中", page([]))
        failed = page([], warnings=["仓库不可用"])
        self.assertIn("仓库不可用", failed)
        self.assertNotIn("没有命中", failed)
        partial = page([mr(ai_error="模型超时")], warnings=["缺少基线"])
        for expected in ["模型超时", "缺少基线", "Resize disk", "-grow()"]:
            self.assertIn(expected, partial)

    def test_current_ticket_from_description_is_not_lost_when_title_has_no_key(self):
        html = page([mr(description="Resolves: [TEST-14](https://jira.test/browse/TEST-14)",
                        hits=[{**change(), "count": 5}])])
        urls = [attrs["href"] for tag, attrs in Tags(html).tags if tag == "a"]
        self.assertEqual(urls.count("https://jira.test/browse/TEST-14"), 1)
        self.assertIn("5 行", html)

    def test_all_direct_hits_before_one_collapsed_group_of_weaker_matches(self):
        hits = [change("link"), change(), change("related"), change(), change("related")]
        html = page([mr(hits=hits)])
        primary, group, extra = html.partition("另有 3 处关联")
        self.assertTrue(group)
        self.assertEqual(primary.count("直接改动 · 1 行"), 2)
        self.assertEqual(extra.count("同一函数 · 1 行"), 2)
        self.assertIn("符号链接 · 1 行", extra)
        self.assertFalse(any("open" in attrs for tag, attrs in Tags(html).tags if tag == "details"))

    def test_related_only_card_keeps_first_function_visible_and_all_diffs_available(self):
        hits = [change("link"), change("related"), change("related")]
        primary, group, extra = page([mr(hits=hits)]).partition("另有 2 处关联")
        self.assertTrue(group)
        self.assertIn("同一函数 · 1 行", primary)
        self.assertEqual(primary.count("+grow(skip=True)"), 1)
        self.assertEqual(extra.count("+grow(skip=True)"), 2)
        self.assertNotIn("另有", page([mr(hits=[change("link")])]))

    def test_relocated_lines_and_issue_subjects_are_visible_and_escaped(self):
        hit = {**change(), "relocated_diff": "@@ -45 +45 @@\n+extract<T>();"}
        html = page([mr(hits=[hit], issues={"TEST-42": "测试 <fixture>"})])
        self.assertIn("本次 MR 在同一文件中新增的相似代码", html)
        self.assertIn("+extract&lt;T&gt;();", html)
        self.assertIn("测试 &lt;fixture&gt;", html)
        self.assertNotIn("新增的相似代码", page([mr()]))

    def test_untrusted_data_stays_text_and_cannot_supply_active_urls(self):
        attack = '"><img src=x onerror="run()"><script>run()</script>'
        hit = {**change(), "diff": "+" + attack, "subject": attack, "path": attack}
        item = mr(title=attack, web_url="javascript:alert(1)", hits=[hit],
                  ai=dict(history=attack, impact=attack, checks=[attack]))
        html = page([item], jira_url="file:///tmp", warnings=[attack])
        self.assertIn("&lt;img", html)
        for tag, attrs in Tags(html).tags:
            self.assertNotIn(tag, ("img", "script", "iframe"))
            self.assertNotIn("onerror", attrs)
            if tag == "a":
                self.assertTrue(attrs["href"].startswith(("https://", "http://")))
