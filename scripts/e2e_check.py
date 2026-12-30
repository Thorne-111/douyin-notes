"""命令行链路自检：默认全离线（不碰网络、不跑模型），加 --real <链接> 才真跑一条。

离线部分验证的是「入口护栏」：坏链接、空输入、Web 在跑任务时拒绝、分类自动建、库不存在时自建。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db.migrate import connect, init_db, now_iso  # noqa: E402
from scripts.run import DEFAULT_DB, LOG_DIR, _resolve_category, process  # noqa: E402


def offline_checks(db_path: Path) -> dict:
    results: dict = {}
    results["1_bad_link"] = process("这是一段没有任何链接的普通文字", "AI", db_path=db_path)
    results["2_empty"] = process("", "AI", db_path=db_path)
    # 库不存在时能不能自建：只开库、读表数，不发网络请求
    from scripts.run import _open_db

    fresh = db_path.parent / "fresh.db"
    connection = _open_db(fresh)
    try:
        tables = connection.execute(
            "SELECT count(*) AS n FROM sqlite_master WHERE type='table'"
        ).fetchone()["n"]
        version = connection.execute("PRAGMA user_version").fetchone()[0]
    finally:
        connection.close()
    results["3_missing_db_is_created"] = {
        "created": fresh.exists(),
        "tables": tables,
        "user_version": version,
    }

    con = connect(str(db_path))
    try:
        con.execute(
            "INSERT INTO task (id, kind, share_text, category_id, status, stage, queued_at)"
            " VALUES ('t_selftest','create','',1,'running','fetch_meta',?)",
            (now_iso(),),
        )
        con.commit()
        with_busy = process("https://www.douyin.com/video/123", "AI", db_path=db_path)
        results["4_busy_rejected"] = {"error_type": with_busy["error_type"],
                                      "message": with_busy["message"]}
        con.execute("DELETE FROM task WHERE id='t_selftest'")
        con.commit()

        created, _ = _resolve_category(con, "自检分类")
        again, _ = _resolve_category(con, "自检分类")
        results["5_category_reused"] = {"first": created, "second": again, "same": created == again}
        con.execute("DELETE FROM category WHERE name='自检分类'")
        con.commit()
    finally:
        con.close()
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="命令行链路自检")
    parser.add_argument("--real", default=None, help="真跑一条分享文本/链接（会联网并跑 ASR）")
    parser.add_argument("--db", default=None, help="离线自检用的临时库路径，默认用临时目录")
    args = parser.parse_args(argv)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if args.real:
        results = {"real_run": process(args.real, None, db_path=DEFAULT_DB)}
    else:
        if args.db:
            db_path = Path(args.db)
        else:
            tmp = TemporaryDirectory()
            db_path = Path(tmp.name) / "selftest.db"
            init_db(str(db_path))
        results = offline_checks(db_path)

    report = LOG_DIR / "e2e_report.json"
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    print(f"\n自检报告已写：{report}")

    # 这些场景本来就是「应该失败」，所以按 error_type 判断，而不是看 ok
    expected = {"1_bad_link": "invalid_url", "2_empty": "invalid_url", "4_busy_rejected": "busy"}
    problems = [
        key
        for key, want in expected.items()
        if (results.get(key) or {}).get("error_type") != want
    ]
    if "3_missing_db_is_created" in results and not results["3_missing_db_is_created"].get("created"):
        problems.append("3_missing_db_is_created")
    if "5_category_reused" in results and not results["5_category_reused"].get("same"):
        problems.append("5_category_reused")
    if args.real:
        problems += [] if results["real_run"].get("ok") else ["real_run"]

    print("自检结果：" + ("全部符合预期" if not problems else f"不符合预期 {problems}"))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
