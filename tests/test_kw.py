"""工程2・3（基本 KW・KW 選出）のテスト。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from kiji_agent.cli import main
from kiji_agent.db import service as db
from kiji_agent.kw import filter as kwfilter
from kiji_agent.kw import service as kw
from kiji_agent.kw import sources
from kiji_agent.kw.models import Idea, Seeds, canon
from kiji_agent.paths import company_dir

KEY = db.DEMO_KEY
SEEDS = {
    "approved": True,
    "seeds": [
        {"keyword": "浴室リフォーム", "reason": "主力サービス"},
        {"keyword": "キッチンリフォーム", "reason": "主力サービス"},
        {"keyword": "トイレ交換", "reason": "主力サービス"},
    ],
}


@pytest.fixture
def demo(tmp_path: Path) -> Path:
    db.init_demo(root=tmp_path)
    db.build(KEY, root=tmp_path)
    return tmp_path


def _seeds(root: Path, approved: bool = True) -> Path:
    d = company_dir(KEY, root)
    (d / "seeds.yaml").write_text(
        yaml.safe_dump({**SEEDS, "approved": approved}, allow_unicode=True), "utf-8"
    )
    return d


def test_canon_ignores_order_width_and_case() -> None:
    assert canon("浴室リフォーム　費用") == canon("費用 浴室リフォーム")
    assert canon("ＤＩＹ トイレ") == canon("トイレ diy")


def test_seeds_reject_duplicates() -> None:
    with pytest.raises(ValueError, match="重複"):
        Seeds.model_validate(
            {"seeds": [{"keyword": "a b", "reason": "x"}, {"keyword": "b a", "reason": "y"}]}
        )


def test_ideas_require_approved_seeds(demo: Path) -> None:
    with pytest.raises(kw.NotApprovedError, match="基本 KW が無い"):
        kw.ideas_from_sample(KEY, root=demo)
    _seeds(demo, approved=False)
    with pytest.raises(kw.NotApprovedError, match="未承認"):
        kw.ideas_from_sample(KEY, root=demo)


def test_filter_drops_and_flags(demo: Path) -> None:
    _seeds(demo)
    kw.ideas_from_sample(KEY, root=demo)
    result = kw.filter_candidates(KEY, root=demo)
    kws = kw.load_keywords(company_dir(KEY, demo))
    words = {c.keyword: c for c in kws.candidates}
    # 除外語・扱わない話題・検索数の帯・語順違いの重複は候補に残らない
    assert "浴室リフォーム 求人" not in words
    assert "キッチン 外壁塗装 同時" not in words
    assert "浴室リフォーム" not in words  # 検索数が多すぎる
    assert not ("浴室リフォーム 工期" in words and "工期 浴室リフォーム" in words)
    assert set(result["dropped"]) >= {"除外語", "扱わない話題・語", "検索数が多すぎる", "検索数が少ない"}
    # 他社名・商圏外の地名は残すが、疑いを付ける
    assert any("ニトリ" in r for r in words["ニトリ キッチン リフォーム"].auto_reasons)
    assert any("大阪" in r for r in words["浴室リフォーム 大阪"].auto_reasons)
    assert words["浴室リフォーム 工期"].auto_reasons == []
    # 記事にしやすい語（whitelist）を含む候補が先に並ぶ
    whitelist = kwfilter.load_config().whitelist
    assert any(w in kws.candidates[0].keyword for w in whitelist)
    assert not any(w in kws.candidates[-1].keyword for w in whitelist)


def _select(d: Path, picks: dict[str, str]) -> None:
    data = yaml.safe_load((d / "keywords.yaml").read_text("utf-8"))
    for c in data["candidates"]:
        if c["keyword"] in picks:
            c["status"], c["reason"] = "selected", picks[c["keyword"]]
        else:
            c["status"], c["reason"] = "rejected", "今回は記事にしない"
    (d / "keywords.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")


def test_check_and_commit_flow(demo: Path) -> None:
    d = _seeds(demo)
    kw.ideas_from_sample(KEY, root=demo)
    kw.filter_candidates(KEY, root=demo)
    assert not kw.check(KEY, root=demo)["ok"]  # 1本も選んでいない

    _select(d, {"浴室リフォーム 工期": "", "ニトリ キッチン リフォーム": ""})
    errors = " ".join(e["message"] for e in kw.check(KEY, root=demo)["errors"])
    assert "理由" in errors and "混入の疑い" in errors

    _select(d, {"浴室リフォーム 工期": "工期の自社事実がそろっている", "ニトリ キッチン リフォーム": ""})
    data = yaml.safe_load((d / "keywords.yaml").read_text("utf-8"))
    for c in data["candidates"]:
        if c["keyword"] == "ニトリ キッチン リフォーム":
            c["status"], c["reason"] = "rejected", "他社名"
    (d / "keywords.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
    result = kw.check(KEY, root=demo)
    assert result["ok"], result
    assert result["selected"] == ["浴室リフォーム 工期"]

    with pytest.raises(kw.NotApprovedError):
        kw.commit(KEY, root=demo)
    data["approved"] = True
    (d / "keywords.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
    assert kw.commit(KEY, root=demo)["added"] == ["浴室リフォーム 工期"]
    assert kw.commit(KEY, root=demo)["added"] == []  # 2回目は足さない
    assert kw.check(KEY, root=demo)["ok"]
    with pytest.raises(kw.NotApprovedError, match="承認済み"):
        kw.filter_candidates(KEY, root=demo)


def test_used_keywords_block_other_companies(demo: Path) -> None:
    other = company_dir("other-co", demo)
    other.mkdir(parents=True)
    (other / "kw_history.jsonl").write_text(
        json.dumps({"keyword": "工期 浴室リフォーム", "company": "other-co", "used_at": "2026-12-01"}) + "\n",
        "utf-8",
    )
    _seeds(demo)
    kw.ideas_from_sample(KEY, root=demo)
    kw.filter_candidates(KEY, root=demo)
    words = {c.keyword for c in kw.load_keywords(company_dir(KEY, demo)).candidates}
    assert "浴室リフォーム 工期" not in words
    assert "工期 浴室リフォーム" not in words


def test_filter_keeps_previous_decisions(demo: Path) -> None:
    d = _seeds(demo)
    kw.ideas_from_sample(KEY, root=demo)
    kw.filter_candidates(KEY, root=demo)
    _select(d, {"浴室リフォーム 工期": "理由あり"})
    kw.filter_candidates(KEY, root=demo)
    c = next(c for c in kw.load_keywords(d).candidates if c.keyword == "浴室リフォーム 工期")
    assert (c.status, c.reason) == ("selected", "理由あり")


# ── 取り込み口 ───────────────────────────────


def _planner_csv(lines: list[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-16")


CSV_ROWS = [
    "Keyword Stats 2026-12-29 at 10_00_00",
    "2025年12月1日 - 2026年11月30日",
    "Keyword\tCurrency\tAvg. monthly searches\tCompetition\tCompetition (indexed value)\tSearches: Nov 2026",
    "浴室リフォーム 工期\tJPY\t590\t中\t40\t500",
    "トイレ交換 時間\tJPY\t880\t低\t12\t900",
    "浴室 手すり\tJPY\t50\t不明\t\t40",
    "\t\t\t\t\t",
]


def test_parse_planner_csv_utf16_with_preamble() -> None:
    ideas = sources.parse_planner_csv(_planner_csv(CSV_ROWS), seed="浴室リフォーム")
    assert [(i.keyword, i.volume, i.competition, i.competition_index) for i in ideas] == [
        ("浴室リフォーム 工期", 590, "MEDIUM", 40),
        ("トイレ交換 時間", 880, "LOW", 12),
        ("浴室 手すり", 50, "UNKNOWN", None),
    ]
    assert all(i.source == "csv" for i in ideas)


def test_parse_planner_csv_range_volume() -> None:
    raw = _planner_csv(
        ["Keyword\tAvg. monthly searches\tCompetition", "浴室 工期\t1K – 10K\t低", "a\t100～1万\t高"]
    )
    ideas = sources.parse_planner_csv(raw)
    assert (ideas[0].volume, ideas[0].volume_range) == (1000, "1K – 10K")
    assert (ideas[1].volume, ideas[1].volume_range) == (100, "100～1万")


def test_parse_planner_csv_japanese_headers_utf8() -> None:
    raw = "キーワード,月間平均検索ボリューム,競合性\n浴室 工期,1,000,高\n".encode("utf-8-sig")
    # カンマ区切りで数字にカンマがあると列がずれる。数字は列の中身だけを読む
    ideas = sources.parse_planner_csv(raw)
    assert ideas[0].keyword == "浴室 工期"


def test_parse_planner_csv_without_header_fails() -> None:
    with pytest.raises(ValueError, match="見出し"):
        sources.parse_planner_csv(b"a,b,c\n1,2,3\n")


def test_import_cli(demo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIJI_WORKSPACE", str(demo))
    _seeds(demo)
    p = tmp_path / "planner.csv"
    p.write_bytes(_planner_csv(CSV_ROWS))
    r = CliRunner().invoke(main, ["kw", "import", KEY, str(p), "--seed", "浴室リフォーム"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["ideas"] == 3
    r = CliRunner().invoke(main, ["kw", "filter", KEY])
    assert r.exit_code == 0, r.output


def test_brand_check_uses_company_context() -> None:
    cfg = kwfilter.load_config()
    ctx = kwfilter.Context(own_names=["そよかぜ住まい工房"], areas=["そよかぜ市"], corpus="浴室 ユニットバス")
    assert kwfilter.brand_check("浴室リフォーム そよかぜ市", cfg, ctx) == []
    assert kwfilter.brand_check("浴室リフォーム 名古屋", cfg, ctx) == ["商圏外の地名: 名古屋"]
    assert any("英字" in r for r in kwfilter.brand_check("bathroom 浴室", cfg, ctx))
    assert kwfilter.brand_check("トイレ交換 diy", cfg, ctx) == []
    idea = Idea(keyword="x", source="sample")
    assert idea.competition == "UNKNOWN"


def test_pending_candidates_block_approved_list(demo: Path) -> None:
    d = _seeds(demo)
    kw.ideas_from_sample(KEY, root=demo)
    kw.filter_candidates(KEY, root=demo)
    data = yaml.safe_load((d / "keywords.yaml").read_text("utf-8"))
    data["candidates"][0]["status"], data["candidates"][0]["reason"] = "selected", "理由"
    (d / "keywords.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
    r = kw.check(KEY, root=demo)
    assert any("判定していない候補" in w["message"] for w in r["warnings"])  # 未承認のうちは警告
    data["approved"] = True
    (d / "keywords.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
    r = kw.check(KEY, root=demo)
    assert not r["ok"] and any("判定していない候補" in e["message"] for e in r["errors"])


def test_commit_refuses_when_check_fails_and_reopen_does_not_self_collide(demo: Path) -> None:
    d = _seeds(demo)
    kw.ideas_from_sample(KEY, root=demo)
    kw.filter_candidates(KEY, root=demo)
    _select(d, {"浴室リフォーム 工期": "工期の自社事実がそろっている"})
    data = yaml.safe_load((d / "keywords.yaml").read_text("utf-8"))
    data["candidates"][-1]["status"] = "pending"  # 判定していない候補を残す
    data["approved"] = True
    (d / "keywords.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
    with pytest.raises(kw.NotApprovedError):
        kw.commit(KEY, root=demo)
    assert not (d / "kw_history.jsonl").exists()

    data["candidates"][-1]["status"], data["candidates"][-1]["reason"] = "rejected", "外す"
    (d / "keywords.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
    assert kw.commit(KEY, root=demo)["added"] == ["浴室リフォーム 工期"]
    data["approved"] = False  # commit の後で直すために承認を外す
    (d / "keywords.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")
    assert kw.check(KEY, root=demo)["ok"]  # 自分の commit とはぶつからない
