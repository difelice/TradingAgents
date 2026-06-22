"""Tests for env-driven CLI behavior (#897, #873).

The config-layer override (TRADINGAGENTS_* -> DEFAULT_CONFIG) is covered by
test_env_overrides.py. These tests cover the CLI layer: an env-configured
provider/model/language must skip its interactive prompt and use the value.
"""

import os
import unittest
from pathlib import Path
from unittest import mock

import pytest


@pytest.mark.unit
class TestProviderDefaultUrl(unittest.TestCase):
    def test_known_providers_resolve(self):
        from cli.utils import provider_default_url
        self.assertEqual(provider_default_url("openai"), "https://api.openai.com/v1")
        self.assertEqual(provider_default_url("DeepSeek"), "https://api.deepseek.com")
        self.assertIsNone(provider_default_url("google"))  # uses SDK default

    def test_unknown_provider_returns_none(self):
        from cli.utils import provider_default_url
        self.assertIsNone(provider_default_url("not-a-provider"))

    def test_ollama_honors_base_url_env(self):
        from cli.utils import provider_default_url
        with mock.patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://host:1234/v1"}):
            self.assertEqual(provider_default_url("ollama"), "http://host:1234/v1")


@pytest.mark.unit
class TestCliSkipsPromptsFromEnv(unittest.TestCase):
    def test_env_config_skips_llm_prompts(self):
        import cli.main as m

        env = {
            "TRADINGAGENTS_LLM_PROVIDER": "openai",
            "TRADINGAGENTS_DEEP_THINK_LLM": "kimi-k2.5",
            "TRADINGAGENTS_QUICK_THINK_LLM": "deepseek-v4-pro",
            "TRADINGAGENTS_LLM_BACKEND_URL": "https://opencode.ai/zen/go/v1",
            "TRADINGAGENTS_OUTPUT_LANGUAGE": "Japanese",
        }
        fake_cfg = dict(m.DEFAULT_CONFIG)
        fake_cfg.update({
            "llm_provider": "openai",
            "backend_url": "https://opencode.ai/zen/go/v1",
            "quick_think_llm": "deepseek-v4-pro",
            "deep_think_llm": "kimi-k2.5",
            "output_language": "Japanese",
        })

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(m, "DEFAULT_CONFIG", fake_cfg), \
             mock.patch.object(m, "fetch_announcements", return_value=None), \
             mock.patch.object(m, "display_announcements"), \
             mock.patch.object(m, "get_ticker", return_value="AAPL"), \
             mock.patch.object(m, "get_analysis_date", return_value="2026-05-29"), \
             mock.patch.object(m, "select_analysts", return_value=[]), \
             mock.patch.object(m, "select_research_depth", return_value=1), \
             mock.patch.object(m, "ensure_api_key") as ensure_key, \
             mock.patch.object(m, "select_llm_provider") as prompt_provider, \
             mock.patch.object(m, "ask_output_language") as prompt_lang, \
             mock.patch.object(m, "select_shallow_thinking_agent") as prompt_quick, \
             mock.patch.object(m, "select_deep_thinking_agent") as prompt_deep:
            sel = m.get_user_selections()

        # None of the LLM selection prompts should have been shown.
        prompt_provider.assert_not_called()
        prompt_lang.assert_not_called()
        prompt_quick.assert_not_called()
        prompt_deep.assert_not_called()
        # API key is still verified for the env-configured provider.
        ensure_key.assert_called_once()

        # The env values flow into the returned selections.
        self.assertEqual(sel["llm_provider"], "openai")
        self.assertEqual(sel["backend_url"], "https://opencode.ai/zen/go/v1")
        self.assertEqual(sel["shallow_thinker"], "deepseek-v4-pro")
        self.assertEqual(sel["deep_thinker"], "kimi-k2.5")
        self.assertEqual(sel["output_language"], "Japanese")

    def test_force_llm_picker_overrides_provider_env_skip(self):
        import cli.main as m

        env = {
            "TRADINGAGENTS_LLM_PROVIDER": "codex_subscription",
            "TRADINGAGENTS_FORCE_LLM_PICKER": "true",
            "TRADINGAGENTS_DEEP_THINK_LLM": "deep-model-from-env",
            "TRADINGAGENTS_QUICK_THINK_LLM": "quick-model-from-env",
            "TRADINGAGENTS_OUTPUT_LANGUAGE": "English",
        }
        fake_cfg = dict(m.DEFAULT_CONFIG)
        fake_cfg.update({
            "llm_provider": "codex_subscription",
            "backend_url": None,
            "quick_think_llm": "quick-model-from-env",
            "deep_think_llm": "deep-model-from-env",
        })

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(m, "DEFAULT_CONFIG", fake_cfg), \
             mock.patch.object(m, "fetch_announcements", return_value=None), \
             mock.patch.object(m, "display_announcements"), \
             mock.patch.object(m, "get_ticker", return_value="AAPL"), \
             mock.patch.object(m, "get_analysis_date", return_value="2026-05-29"), \
             mock.patch.object(m, "select_analysts", return_value=[]), \
             mock.patch.object(m, "select_research_depth", return_value=1), \
             mock.patch.object(m, "select_llm_provider", return_value=("ollama", "http://ollama:11434/v1")) as prompt_provider, \
             mock.patch.object(m, "confirm_ollama_endpoint"), \
             mock.patch.object(m, "ensure_api_key") as ensure_key, \
             mock.patch.object(m, "select_shallow_thinking_agent") as prompt_quick, \
             mock.patch.object(m, "select_deep_thinking_agent") as prompt_deep:
            sel = m.get_user_selections()

        prompt_provider.assert_called_once()
        prompt_quick.assert_not_called()
        prompt_deep.assert_not_called()
        ensure_key.assert_called_once_with("ollama")
        self.assertEqual(sel["llm_provider"], "ollama")
        self.assertEqual(sel["backend_url"], "http://ollama:11434/v1")
        self.assertEqual(sel["shallow_thinker"], "quick-model-from-env")
        self.assertEqual(sel["deep_thinker"], "deep-model-from-env")

    def test_report_save_and_display_can_be_automated_from_env(self):
        import cli.main as m

        env = {
            "TRADINGAGENTS_AUTO_SAVE_REPORT": "true",
            "TRADINGAGENTS_REPORT_SAVE_PATH": "/tmp/tradingagents-report",
            "TRADINGAGENTS_AUTO_DISPLAY_REPORT": "true",
        }
        final_state = {"market_report": "Market report"}
        selections = {"ticker": "AAPL"}

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(m.typer, "prompt") as prompt, \
             mock.patch.object(m, "save_report_to_disk", return_value=Path("complete_report.md")) as save, \
             mock.patch.object(m, "display_complete_report") as display:
            m.handle_post_analysis_report(final_state, selections)

        prompt.assert_not_called()
        save.assert_called_once_with(final_state, "AAPL", Path("/tmp/tradingagents-report"))
        display.assert_called_once_with(final_state)

    def test_report_save_and_display_can_be_disabled_from_env(self):
        import cli.main as m

        env = {
            "TRADINGAGENTS_AUTO_SAVE_REPORT": "false",
            "TRADINGAGENTS_AUTO_DISPLAY_REPORT": "false",
        }
        final_state = {"market_report": "Market report"}
        selections = {"ticker": "AAPL"}

        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(m.typer, "prompt") as prompt, \
             mock.patch.object(m, "save_report_to_disk") as save, \
             mock.patch.object(m, "display_complete_report") as display:
            m.handle_post_analysis_report(final_state, selections)

        prompt.assert_not_called()
        save.assert_not_called()
        display.assert_not_called()


if __name__ == "__main__":
    unittest.main()
