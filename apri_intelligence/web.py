"""Read-only B routes registered on A's existing Flask application."""

import json
import os
import sqlite3

from flask import abort, g, jsonify, request

from .extraction import CONFIG
from .assistant import assistant_turn
from .assistant_intent import LocalIntent
from .assistant_tools import evaluation_diagnostics
from .rankings import build_rankings, iso, recommend


def register_intelligence_routes(app, selection_for_day, today):
    def selection_inputs(as_of):
        if not iso(as_of) or iso(as_of) != as_of:
            abort(400, description="as_of 应使用 YYYY-MM-DD")
        policy = json.loads((CONFIG / "ranking-policy.json").read_text(encoding="utf-8"))
        return selection_for_day(as_of), policy

    def assistant_inputs(as_of):
        try:
            bundle, policy = selection_inputs(as_of)
            return bundle, build_rankings(bundle, policy), policy
        except (OSError, KeyError, TypeError, ValueError, sqlite3.Error):
            abort(503, description="选型数据暂不可用，请检查本机数据库和配置")

    def rankings():
        if "intelligence_rankings" not in g:
            as_of = request.args.get("as_of", today())
            try:
                g.intelligence_rankings = build_rankings(*selection_inputs(as_of))
            except (OSError, KeyError, TypeError, ValueError, sqlite3.Error):
                abort(503, description="榜单暂不可用，请检查选型数据和配置")
        return g.intelligence_rankings

    @app.get("/api/v1/intelligence/rankings")
    def intelligence_rankings():
        return jsonify(rankings())

    @app.get("/api/v1/intelligence/recommendations")
    def intelligence_recommendations():
        currency = request.args.get("currency", "").upper()
        region = request.args.get("region", "").strip()
        tier = request.args.get("tier", "standard").strip()
        if len(currency) != 3 or not currency.isascii() or not currency.isalpha() or not region or not tier:
            abort(400, description="请输入三字母币种、地区和计费档。地区未知时使用 unspecified")
        max_cost = request.args.get("max_cost")
        try:
            limit = float(max_cost) if max_cost is not None else None
            result = recommend(rankings(), currency=currency, region=region, tier=tier, max_cost=limit,
                               weights_status=request.args.get("weights_status", "any"),
                               use_case=request.args.get("use_case", "balanced"))
        except ValueError as error:
            abort(400, description=str(error))
        return jsonify(result)

    @app.post("/api/v1/intelligence/assistant")
    def intelligence_assistant():
        origin = request.headers.get("Origin")
        if origin and origin != request.host_url.rstrip("/"):
            abort(403, description="请从同源项目页面调用选型助手")
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.keys() - {"message", "state", "as_of"}:
            abort(400, description="请提供 JSON 对象，含 message、可选 state 和 as_of")
        day = payload.get("as_of", today())
        if not iso(day) or iso(day) != day:
            abort(400, description="as_of 应使用 YYYY-MM-DD")
        try:
            planner = None
            if app.config.get("APRI_ASSISTANT_MODE", os.environ.get("APRI_ASSISTANT_MODE")) != "rules":
                planner = LocalIntent(os.environ.get("APRI_OLLAMA_MODEL", "qwen3.5:9b"),
                                      os.environ.get("APRI_OLLAMA_URL", "http://127.0.0.1:11434"))
            return jsonify(assistant_turn(payload.get("message"), payload.get("state"), day,
                                          assistant_inputs, planner=planner))
        except ValueError as error:
            abort(400, description=str(error))

    @app.get("/api/v1/intelligence/assistant/diagnostics")
    def intelligence_diagnostics():
        day = request.args.get("as_of", today())
        return jsonify(evaluation_diagnostics(*assistant_inputs(day)))

    @app.get("/selection-assistant")
    def assistant_demo():
        return app.send_static_file("selection-assistant.html")
