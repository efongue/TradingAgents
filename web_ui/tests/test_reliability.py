import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from web_ui.tests.server_fixture import server

SNAPSHOT = """
Latest trading row used: 2026-08-21

| Field | Value |
| Open | 742.20 |
| High | 756.10 |
| Low | 738.30 |
| Close | 750.00 |
| Volume | 14500000 |
"""

OLLAMA_RUNTIME = {
    "context_window_tokens": 4096,
    "context_source": "Capacité annoncée par la passerelle",
    "model_capacity_tokens": 40960,
}


class ReliabilityTests(TestCase):
    def test_capabilities_follow_the_engine_analyst_registry(self):
        capabilities = server.tradingagents_capabilities()
        analyst_ids = [analyst["id"] for analyst in capabilities["analysts"]]

        self.assertEqual(analyst_ids, list(server.ANALYST_NODE_SPECS))
        self.assertEqual(set(analyst_ids), set(server.ALLOWED_ANALYSTS))
        self.assertTrue(all(analyst["description"] for analyst in capabilities["analysts"]))
        sentiment = next(analyst for analyst in capabilities["analysts"] if analyst["id"] == "social")
        self.assertEqual(sentiment["name"], "Sentiment du marché")
        self.assertEqual(
            sentiment["description"],
            "Perception des investisseurs et réseaux spécialisés.",
        )
        self.assertEqual(sentiment["engine_name"], "Sentiment Analyst")
        self.assertEqual(len(capabilities["data_steps"]), 6)
        self.assertTrue(all(step["status"] == "pending" for step in capabilities["data_steps"]))

    def test_data_progress_advances_real_substeps(self):
        job_id = "data-progress-test"
        server.JOBS[job_id] = {"data_steps": server.data_steps(0), "logs": []}
        try:
            server.record_data_progress(
                job_id,
                "ohlcv_loaded",
                {"rows": 252, "latest_date": "2026-08-24"},
            )
            current = server.JOBS[job_id]["data_steps"]
            self.assertEqual(current[0]["status"], "complete")
            self.assertEqual(current[1]["status"], "active")
            self.assertIn("252 séances", current[0]["detail"])

            server.record_data_progress(
                job_id,
                "indicators_calculated",
                {"available": 10, "total": 11},
            )
            current = server.JOBS[job_id]["data_steps"]
            self.assertEqual(current[4]["status"], "warning")
            self.assertEqual(current[5]["status"], "active")
        finally:
            server.JOBS.pop(job_id, None)

    def test_active_data_error_identifies_the_failing_substep(self):
        failed = server.fail_active_data_step(
            server.data_steps(0),
            "No OHLCV data available for INVALIDZZZZZ.",
        )

        self.assertEqual(failed[0]["status"], "error")
        self.assertIn("INVALIDZZZZZ", failed[0]["detail"])
        self.assertTrue(all(step["status"] == "pending" for step in failed[1:]))

    def test_data_stage_describes_the_verified_collection(self):
        detail = server.stages(0)[0]["detail"]

        self.assertIn("Yahoo Finance", detail)
        self.assertIn("OHLCV", detail)
        self.assertIn("30 dernières clôtures", detail)
        self.assertIn("calcul local de 11 indicateurs", detail)

    def test_snapshot_extracts_verified_close_and_date(self):
        snapshot = server.parse_snapshot(SNAPSHOT)

        self.assertEqual(snapshot["latest_date"], "2026-08-21")
        self.assertEqual(snapshot["close"], 750.0)

    def test_inconsistent_price_blocks_decision(self):
        snapshot = server.parse_snapshot(SNAPSHOT)

        result = server.reliability_checks(snapshot, "Prix d’entrée à 515.00", 4)

        self.assertTrue(result["blocked"])
        self.assertIn(515.0, result["price_candidates"])

    def test_consistent_price_keeps_decision_available(self):
        snapshot = server.parse_snapshot(SNAPSHOT)

        result = server.reliability_checks(snapshot, "Prix d’entrée à 745.00", 4)

        self.assertFalse(result["blocked"])

    def test_missing_verified_price_blocks_decision(self):
        result = server.reliability_checks({"close": None, "latest_date": None}, "ACHETER", 4)

        self.assertTrue(result["blocked"])

    def test_depth_applies_bounded_local_output_budget(self):
        class Llm:
            max_tokens = None

        class Graph:
            quick_thinking_llm = Llm()
            deep_thinking_llm = Llm()

        graph = Graph()

        budget = server.apply_output_budget(graph, 2)

        self.assertEqual(budget, 1000)
        self.assertEqual(graph.quick_thinking_llm.max_tokens, 1000)
        self.assertEqual(graph.deep_thinking_llm.max_tokens, 1000)

    def test_context_usage_exposes_prompt_output_and_limit(self):
        limits = {
            **server.analysis_limits(depth=3, analyst_count=4),
            **OLLAMA_RUNTIME,
            "max_output_tokens": 1600,
        }

        usage = server.context_usage(limits, prompt_tokens=4007)

        self.assertEqual(usage["context_window_tokens"], 4096)
        self.assertEqual(usage["max_output_tokens"], 1600)
        self.assertEqual(usage["estimated_request_tokens"], 5607)
        self.assertEqual(usage["state"], "critical")

    def test_runtime_reads_the_configured_gateway_model(self):
        payload = {"data": [{
            "id": server.MODEL,
            "max_input_tokens": 272000,
            "max_output_tokens": 128000,
            "capabilities": {"tool_calling": True, "reasoning": True},
        }]}

        with (
            patch.object(server, "LLM_ENDPOINT", "https://example.invalid/v1"),
            patch.object(server, "llm_json", return_value=payload) as request,
        ):
            runtime = server.llm_runtime_info()
        request.assert_called_once_with("/models")

        self.assertTrue(runtime["online"])
        self.assertEqual(runtime["active_model"], server.MODEL)
        self.assertEqual(runtime["capabilities"]["max_input_tokens"], 272000)
        self.assertEqual(runtime["capabilities"]["max_output_tokens"], 128000)
        self.assertTrue(runtime["capabilities"]["tool_calling"])

    def test_runtime_is_offline_when_the_configured_model_is_missing(self):
        with (
            patch.object(server, "LLM_ENDPOINT", "https://example.invalid/v1"),
            patch.object(server, "llm_json", return_value={"data": []}) as request,
        ):
            runtime = server.llm_runtime_info()
        request.assert_called_once_with("/models")

        self.assertFalse(runtime["online"])
        self.assertIsNone(runtime["capabilities"]["max_input_tokens"])

    def test_runtime_skips_discovery_when_no_endpoint_is_configured(self):
        with patch.object(server, "LLM_ENDPOINT", ""), patch.object(server, "llm_json") as request:
            runtime = server.llm_runtime_info()
        request.assert_not_called()
        self.assertFalse(runtime["online"])

    def test_model_capacity_is_not_presented_as_an_active_window(self):
        runtime = {"capabilities": {"max_input_tokens": 272000}}

        limits = server.analysis_limits(1, 1, runtime)

        self.assertIsNone(limits["context_window_tokens"])
        self.assertEqual(limits["model_capacity_tokens"], 272000)

    def test_web_config_preserves_env_selected_provider(self):
        config = server.web_analysis_config(1)

        self.assertEqual(config["llm_provider"], server.DEFAULT_CONFIG["llm_provider"])
        self.assertEqual(config["backend_url"], server.DEFAULT_CONFIG["backend_url"])
        self.assertEqual(config["quick_think_llm"], server.DEFAULT_CONFIG["quick_think_llm"])

    def test_effective_parameters_expose_sources_news_memory_and_resume(self):
        config = server.web_analysis_config(3)
        config["benchmark_ticker"] = None
        events = [
            {
                "source": "Yahoo Finance",
                "label": "Cours OHLCV et contrôle préalable",
                "tool": "build_verified_market_snapshot",
                "status": "ok",
                "inputs": {},
            },
            {
                "source": "Yahoo Finance",
                "label": "Actualités de l’entreprise",
                "tool": "get_news",
                "status": "ok",
                "inputs": {"start_date": "2026-08-17", "end_date": "2026-08-24"},
                "articles_returned": 4,
            },
        ]

        parameters = server.analysis_parameters(
            ticker="AAPL",
            analysts=["market", "news", "social", "fundamentals"],
            depth=3,
            config=config,
            limits=server.analysis_limits(3, 4, OLLAMA_RUNTIME),
            events=events,
            completed_calls=25,
            llm_errors=0,
            memory_used=True,
            resumed_from_step=7,
        )

        self.assertEqual(parameters["debates"]["investment"], 3)
        self.assertEqual(parameters["calls"]["estimated"], 27)
        self.assertEqual(parameters["output_tokens_per_call"], 1600)
        self.assertEqual(parameters["sources"][0]["name"], "Yahoo Finance")
        self.assertEqual(parameters["news"]["requests"][0]["articles_returned"], 4)
        self.assertEqual(parameters["benchmark"], "SPY")
        self.assertTrue(parameters["memory"]["used"])
        self.assertTrue(parameters["attempts"]["resumed"])

    def test_progress_callback_records_actual_news_tool_use(self):
        job_id = "parameter-test"
        server.JOBS[job_id] = {
            "llm_calls": 0,
            "llm_errors": 0,
            "tool_calls": 0,
            "logs": [],
            "limits": server.analysis_limits(1, 1, OLLAMA_RUNTIME),
            "source_events": [],
        }
        try:
            callback = server.ProgressCallback(job_id, 10, server.web_analysis_config(1))
            callback.on_tool_start(
                {"name": "get_news"},
                '{"ticker":"AAPL","start_date":"2026-08-17","end_date":"2026-08-24"}',
                run_id="news-run",
            )
            callback.on_tool_end("### Article un\nTexte\n\n### Article deux\nTexte", run_id="news-run")

            event = server.JOBS[job_id]["source_events"][0]
            self.assertEqual(event["source"], "Yahoo Finance")
            self.assertEqual(event["status"], "ok")
            self.assertEqual(event["articles_returned"], 2)
        finally:
            server.JOBS.pop(job_id, None)

    def test_graph_nodes_drive_real_analyst_and_debate_substeps(self):
        job_id = "graph-progress-test"
        with TemporaryDirectory() as temp_dir, patch.object(server, "REPORTS_DIR", Path(temp_dir)):
            server.JOBS[job_id] = {
                "stages": server.stages(1),
                "stage_steps": server.workflow_stage_steps(job_id, ["market"]),
                "logs": [],
            }
            try:
                server.record_graph_node_start(job_id, "Market Analyst")
                analyst_step = server.JOBS[job_id]["stage_steps"]["analysts"][0]
                self.assertEqual(analyst_step["status"], "active")

                server.record_graph_node_complete(
                    job_id,
                    "Market Analyst",
                    {"market_report": "# Rapport marché"},
                )
                analyst_step = server.JOBS[job_id]["stage_steps"]["analysts"][0]
                self.assertEqual(analyst_step["status"], "complete")
                self.assertEqual(
                    analyst_step["report_url"],
                    f"/api/jobs/{job_id}/reports/market.md",
                )
                self.assertTrue((Path(temp_dir) / job_id / "1_analysts" / "market.md").is_file())

                server.record_graph_node_start(job_id, "Bull Researcher")
                bull_step = server.JOBS[job_id]["stage_steps"]["debate"][0]
                self.assertEqual(bull_step["status"], "active")
                self.assertEqual(server.JOBS[job_id]["stages"][2]["status"], "active")

                server.record_graph_node_complete(
                    job_id,
                    "Bull Researcher",
                    {"investment_debate_state": {"bull_history": "Argument haussier"}},
                )
                bull_step = server.JOBS[job_id]["stage_steps"]["debate"][0]
                self.assertEqual(bull_step["status"], "complete")
                self.assertTrue((Path(temp_dir) / job_id / "2_research" / "bull.md").is_file())
            finally:
                server.JOBS.pop(job_id, None)

    def test_progress_callback_uses_langgraph_node_lifecycle(self):
        job_id = "callback-node-test"
        with TemporaryDirectory() as temp_dir, patch.object(server, "REPORTS_DIR", Path(temp_dir)):
            server.JOBS[job_id] = {
                "stages": server.stages(1),
                "stage_steps": server.workflow_stage_steps(job_id, ["market"]),
                "logs": [],
                "llm_calls": 0,
                "limits": server.analysis_limits(1, 1, OLLAMA_RUNTIME),
            }
            try:
                callback = server.ProgressCallback(job_id, 8, server.web_analysis_config(1))
                callback.on_chain_start(
                    {},
                    {},
                    run_id="market-node-run",
                    name="Market Analyst",
                    metadata={"langgraph_node": "Market Analyst"},
                )
                callback.on_chain_end(
                    {"market_report": "Rapport observé"},
                    run_id="market-node-run",
                )

                step = server.JOBS[job_id]["stage_steps"]["analysts"][0]
                self.assertEqual(step["status"], "complete")
                self.assertIsNotNone(step["report_url"])
            finally:
                server.JOBS.pop(job_id, None)

    def test_gateway_500_under_context_pressure_gets_clear_diagnostic(self):
        limits = {
            **server.analysis_limits(3, 4),
            **OLLAMA_RUNTIME,
            "max_output_tokens": 1600,
        }
        job = {"limits": server.context_usage(limits, 4007)}

        failure = server.describe_analysis_error(RuntimeError("Error code: 500 - Internal Server Error"), job)

        self.assertEqual(failure["code"], "context_limit")
        self.assertIn("4 007 tokens", failure["message"])
        self.assertIn("4 096", failure["message"])
        self.assertIn("Réduisez la profondeur", failure["recommendation"])

    def test_generic_error_is_not_mislabeled_as_context_limit(self):
        job = {"limits": server.analysis_limits(1, 1, OLLAMA_RUNTIME)}

        failure = server.describe_analysis_error(ValueError("Cours indisponible"), job)

        self.assertEqual(failure["code"], "analysis_error")
        self.assertIn("ValueError", failure["technical"])

    def test_legacy_history_restores_saved_report_sections(self):
        history_id = "12345678-abcd-4abc-8abc-123456789abc"
        with TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            history_file = data_dir / "history.json"
            reports_dir = data_dir / "reports"
            report_dir = reports_dir / history_id
            (report_dir / "2_research").mkdir(parents=True)
            (report_dir / "5_portfolio").mkdir(parents=True)
            (report_dir / "complete_report.md").write_text("# Rapport AAPL", encoding="utf-8")
            (report_dir / "2_research" / "manager.md").write_text("Synthèse recherche", encoding="utf-8")
            (report_dir / "5_portfolio" / "decision.md").write_text("Décision portefeuille", encoding="utf-8")
            history_file.write_text(json.dumps([{
                "id": history_id,
                "ticker": "AAPL",
                "analysis_date": "2026-08-24",
                "display_decision": "ATTENDRE",
                "blocked": False,
                "created_at": "24/08/2026 20:28",
            }]), encoding="utf-8")

            with patch.object(server, "HISTORY_FILE", history_file), patch.object(server, "REPORTS_DIR", reports_dir):
                job = server.load_historical_job(history_id)

        self.assertIsNotNone(job)
        self.assertEqual(job["ticker"], "AAPL")
        self.assertEqual(job["result"]["reports"]["portfolio"], "Décision portefeuille")
        self.assertIn("# Rapport AAPL", job["result"]["complete_report"])
        self.assertFalse(job["result"]["reliability"]["blocked"])
        manager_step = next(
            step for step in job["stage_steps"]["debate"]
            if step["id"] == "research_manager"
        )
        self.assertEqual(manager_step["status"], "complete")
        self.assertIsNone(manager_step["report_url"])
