#!/usr/bin/env python3
"""STAC 外部检索演练（W9 首跑验收项：生态接入，runbook §2）。

口径：用 **pystac-client**（eodag / eodag-labextension 的底层客户端）指向
`<portal>/stac/v1` 做一次真实检索，要求：
- 落地页 `conformsTo` 声明 item-search，`links` 含 `rel=search`；
- `/collections` 可枚举（允许 0 个，记录实际数量）；
- `/search` 返回合法 `FeatureCollection`；
- 目录有条目时，条目 `assets` 的 http(s) href 必须能下载（HEAD 或 Range GET）。

依赖（部署机一次性安装，API 镜像不需要）：
    python3 -m pip install "pystac-client>=0.8,<0.9"

用法：
    python3 backend/scripts/stac_external_search.py                 # 默认打本机门户 8010
    python3 backend/scripts/stac_external_search.py \
        --stac-url https://<portal>/stac/v1 --bbox -10,-10,10,10 --limit 5
    python3 backend/scripts/stac_external_search.py --require-items --json-out var/stac.json

退出码：0 = 全项通过（含资产下载，或目录为空且未要求条目）；
        5 = 协议通过、目录为空（资产下载未验证；加 --require-items 则升级为 1）；
        1 = 任一断言失败；2 = 缺 pystac-client（按上面依赖行安装）。
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request

def _item_search_conformance(conforms: list[str]) -> str | None:
    """返回命中的 item-search 一致性 URI（1.0.x / 1.1.x 都算）。

    pystac-client 0.8.6 / 0.9.0 只匹配 v1.0.x 的 URI，eodag 生态多数装的是它；
    服务端应同时声明 1.0.0，否则 Client.search() 直接抛 DoesNotConformTo。
    """
    for uri in conforms:
        if uri.startswith("https://api.stacspec.org/") and uri.endswith("/item-search"):
            return uri
    return None


def head_or_range(url: str, headers: dict, timeout: float) -> tuple[int, str]:
    """资产可达性探测：先 HEAD，服务不支持 HEAD(405/501) 时退 Range GET（只取 1 字节）。"""
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        req = urllib.request.Request(url, method=method, headers={**headers, **extra})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, method
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (405, 501):
                continue
            return exc.code, method
        except urllib.error.URLError as exc:
            return 0, f"{method}:{exc.reason}"
    return 0, "HEAD+GET 均失败"


def main() -> int:
    parser = argparse.ArgumentParser(description="STAC 外部检索演练（pystac-client）")
    parser.add_argument("--stac-url", default="http://localhost:8010/stac/v1",
                        help="STAC 根地址（默认本机门户反代端口 8010）")
    parser.add_argument("--bbox", default="-10,-10,10,10", help="west,south,east,north")
    parser.add_argument("--datetime", default=None, help="RFC3339 区间或单点，可选")
    parser.add_argument("--limit", type=int, default=5, help="单次检索条目上限")
    parser.add_argument("--asset-probes", type=int, default=2,
                        help="最多探测几个条目资产（0 = 跳过下载验证）")
    parser.add_argument("--api-key", default=None, help="需要鉴权时的 X-API-Key")
    parser.add_argument("--require-items", action="store_true",
                        help="目录必须有条目（有数据的部署用于 CI 门禁）")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()

    try:
        from pystac_client import Client
    except ImportError:
        print("[FAIL] 缺少 pystac-client：python3 -m pip install \"pystac-client>=0.8,<0.9\"")
        return 2

    headers = {"X-API-Key": args.api_key} if args.api_key else {}
    report: dict = {"stac_url": args.stac_url, "bbox": args.bbox, "result": "FAIL"}
    failures: list[str] = []
    t0 = time.perf_counter()

    # ---- 1. 落地页 ----
    try:
        req = urllib.request.Request(args.stac_url, headers=headers)
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            landing = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - 演练脚本要打印具体原因
        print(f"[FAIL] 落地页不可读：{exc}")
        report["error"] = str(exc)
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
        return 1

    conforms = [str(item) for item in (landing.get("conformsTo") or [])]
    search_links = [link for link in (landing.get("links") or [])
                    if link.get("rel") == "search"]
    ok_conforms = _item_search_conformance(conforms)
    ok_search_link = bool(search_links)
    report["landing"] = {
        "stac_version": landing.get("stac_version"),
        "conforms_item_search": ok_conforms,
        "search_links": len(search_links),
    }
    print(f"[1/4] 落地页 {args.stac_url} stac_version={landing.get('stac_version')} "
          f"conformsTo item-search={ok_conforms or 'MISSING'} "
          f"rel=search links={len(search_links)}")
    if not ok_conforms:
        failures.append("落地页 conformsTo 未声明 item-search")
    if not ok_search_link:
        failures.append("落地页 links 缺 rel=search（pystac-client 无法发现检索能力）")

    # ---- 2. 客户端打开 + 集合 ----
    collections = []
    try:
        catalog = Client.open(args.stac_url, headers=headers or None, timeout=args.timeout)
        collections = list(catalog.get_collections())
        report["collections"] = {"count": len(collections),
                                 "ids": [c.id for c in collections][:10]}
        print(f"[2/4] pystac-client 打开成功，collections={len(collections)}")
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] pystac-client 打开目录失败：{exc}")
        report["collections"] = {"count": None, "error": str(exc)}
        failures.append(f"客户端打开失败：{exc}")

    # ---- 3. 检索 ----
    items = []
    if not failures:
        bbox = [float(v) for v in args.bbox.split(",")]
        try:
            search = catalog.search(bbox=bbox, datetime=args.datetime,
                                    limit=args.limit, max_items=args.limit)
            payload = search.item_collection().to_dict()
            got_fc = payload.get("type") == "FeatureCollection"
            items = list(search.item_collection())
            report["search"] = {
                "type": payload.get("type"),
                "returned": len(items),
                "matched": (payload.get("context") or {}).get("matched"),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
            print(f"[3/4] /search 返回 type={payload.get('type')} 条目={len(items)} "
                  f"耗时={(time.perf_counter() - t0) * 1000:.0f}ms")
            if not got_fc:
                failures.append(f"检索响应 type={payload.get('type')}，不是 FeatureCollection")
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] 检索失败：{exc}")
            report["search"] = {"error": str(exc)}
            failures.append(f"检索失败：{exc}")

    # ---- 4. 资产下载 ----
    probe_result = {"probed": 0, "ok": 0, "samples": [], "skipped": 0}
    if items and args.asset_probes > 0:
        http_assets, non_http = [], 0
        for item in items:
            for asset in item.assets.values():
                href = asset.href or ""
                if href.startswith(("http://", "https://")):
                    http_assets.append((item.id, asset.title or asset.name or "", href))
                else:
                    non_http += 1
        probe_result["skipped"] = non_http
        for item_id, name, href in http_assets[: args.asset_probes]:
            status, method = head_or_range(href, headers, args.timeout)
            ok = 200 <= status < 400
            probe_result["probed"] += 1
            probe_result["ok"] += int(ok)
            probe_result["samples"].append({"item": item_id, "asset": name,
                                            "status": status, "method": method})
            print(f"[4/4] 资产探测 {item_id}/{name} -> HTTP {status} ({method}) "
                  f"{'OK' if ok else 'FAIL'}")
        if probe_result["probed"] == 0:
            print("[4/4] 条目无 http(s) 资产，下载验证未执行")
        elif probe_result["ok"] != probe_result["probed"]:
            failures.append(f"资产下载不可用（{probe_result['ok']}/{probe_result['probed']} 可访问）")
    else:
        print("[4/4] 目录无条目，资产下载验证未执行")

    report["assets"] = probe_result
    report["failures"] = failures
    report["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)

    if failures:
        print("RESULT: FAIL")
        for f in failures:
            print(f"  - {f}")
        report["result"] = "FAIL"
        return 1
    if not items and args.require_items:
        print("RESULT: FAIL —— --require-items 但目录为空（先完成一次采集）")
        report["result"] = "FAIL_EMPTY"
        return 1
    if not items:
        print("RESULT: PASS(空目录) —— 协议链路通过，资产下载未验证；有数据后复跑一次")
        report["result"] = "PASS_EMPTY"
        return 5
    print(f"RESULT: PASS —— FeatureCollection {len(items)} 条，资产 {probe_result['ok']}/"
          f"{probe_result['probed']} 可下载")
    report["result"] = "PASS"
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
