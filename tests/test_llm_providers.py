import unittest

from evipick_agent.llm import (
    AnthropicProvider,
    LLMConfig,
    LLMMessage,
    OpenAICompatibleProvider,
    OpenAIProvider,
    create_provider,
    has_llm_credentials,
    load_llm_config,
)


SCHEMA = {
    "type": "object",
    "properties": {"category": {"type": "string"}},
    "required": ["category"],
    "additionalProperties": False,
}


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_json_completion_retries_one_empty_response(self):
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(payload)
            content = "" if len(calls) == 1 else '{"category":"机械键盘"}'
            return {
                "id": "chat_retry",
                "model": payload["model"],
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {},
            }

        provider = OpenAICompatibleProvider(
            "deepseek", "secret", "test-model", "https://api.deepseek.test", transport=transport
        )
        result = await provider.complete_json(
            [LLMMessage("user", "键盘")], SCHEMA, max_tokens=100
        )
        self.assertEqual(result["category"], "机械键盘")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["max_tokens"], 100)
        self.assertEqual(calls[1]["max_tokens"], 200)

    async def test_json_completion_retries_invalid_json_and_accepts_code_fence(self):
        calls = []

        def transport(url, headers, payload, timeout):
            calls.append(payload)
            content = "not-json" if len(calls) == 1 else '```json\n{"category":"耳机"}\n```'
            return {
                "id": "chat_json_retry",
                "model": payload["model"],
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {},
            }

        provider = OpenAICompatibleProvider(
            "deepseek", "secret", "test-model", "https://api.deepseek.test", transport=transport
        )
        result = await provider.complete_json(
            [LLMMessage("user", "耳机")], SCHEMA, max_tokens=100
        )
        self.assertEqual(result["category"], "耳机")
        self.assertEqual(len(calls), 2)

    async def test_deepseek_json_mode_adds_json_instruction_when_prompt_omits_it(self):
        captured = {}

        def transport(url, headers, payload, timeout):
            captured.update(payload=payload)
            return {
                "id": "chat_json_guard",
                "model": payload["model"],
                "choices": [
                    {
                        "message": {"content": '{"category":"电脑"}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {},
            }

        provider = OpenAICompatibleProvider(
            "deepseek",
            "secret",
            "test-model",
            "https://api.deepseek.test",
            transport=transport,
        )
        result = await provider.complete_json(
            [LLMMessage("user", "返回电脑品类")], SCHEMA
        )

        self.assertEqual(result["category"], "电脑")
        self.assertEqual(captured["payload"]["response_format"], {"type": "json_object"})
        self.assertIn("JSON", captured["payload"]["messages"][0]["content"])

    async def test_openai_responses_request_and_parse(self):
        captured = {}

        def transport(url, headers, payload, timeout):
            captured.update(url=url, headers=headers, payload=payload, timeout=timeout)
            return {
                "id": "resp_1",
                "model": "test-openai",
                "status": "completed",
                "output_text": '{"category":"机械键盘"}',
                "usage": {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14},
            }

        provider = OpenAIProvider("secret", "test-openai", "https://api.openai.test/v1", transport=transport)
        result = await provider.complete(
            [LLMMessage("system", "extract"), LLMMessage("user", "键盘")],
            json_schema=SCHEMA,
        )
        self.assertEqual(result.text, '{"category":"机械键盘"}')
        self.assertEqual(captured["url"], "https://api.openai.test/v1/responses")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer secret")
        self.assertFalse(captured["payload"]["store"])
        self.assertEqual(captured["payload"]["text"]["format"]["type"], "json_schema")

    async def test_anthropic_messages_request_and_parse(self):
        captured = {}

        def transport(url, headers, payload, timeout):
            captured.update(url=url, headers=headers, payload=payload)
            return {
                "id": "msg_1",
                "model": "test-claude",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": '{"category":"耳机"}'}],
                "usage": {"input_tokens": 8, "output_tokens": 3},
            }

        provider = AnthropicProvider("secret", "test-claude", "https://api.anthropic.test", transport=transport)
        result = await provider.complete(
            [LLMMessage("system", "extract"), LLMMessage("user", "耳机")],
            json_schema=SCHEMA,
        )
        self.assertEqual(result.usage["total_tokens"], 11)
        self.assertEqual(captured["url"], "https://api.anthropic.test/v1/messages")
        self.assertEqual(captured["headers"]["x-api-key"], "secret")
        self.assertEqual(captured["payload"]["system"], "extract")
        self.assertEqual(captured["payload"]["output_config"]["format"]["type"], "json_schema")

    async def test_multimodal_message_formats_per_provider(self):
        captured = {}

        def chat_transport(url, headers, payload, timeout):
            captured["chat"] = payload
            return {
                "id": "chat_mm",
                "model": payload["model"],
                "choices": [{"message": {"content": '{"category":"手机"}'}, "finish_reason": "stop"}],
                "usage": {},
            }

        message = LLMMessage("user", "看图打分", images=("https://img.test/a.jpg",))
        chat = OpenAICompatibleProvider(
            "deepseek", "secret", "test-model", "https://api.deepseek.test", transport=chat_transport
        )
        await chat.complete_json([message], SCHEMA)
        content = captured["chat"]["messages"][-1]["content"]
        self.assertEqual(content[0], {"type": "text", "text": "看图打分"})
        self.assertEqual(content[1], {"type": "image_url", "image_url": {"url": "https://img.test/a.jpg"}})

        def responses_transport(url, headers, payload, timeout):
            captured["responses"] = payload
            return {"id": "resp_mm", "model": "m", "status": "completed", "output_text": '{"category":"手机"}'}

        responses = OpenAIProvider(
            "secret", "test-openai", "https://api.openai.test/v1", transport=responses_transport
        )
        await responses.complete([message], json_schema=SCHEMA)
        content = captured["responses"]["input"][-1]["content"]
        self.assertEqual(content[0], {"type": "input_text", "text": "看图打分"})
        self.assertEqual(content[1], {"type": "input_image", "image_url": "https://img.test/a.jpg"})

        def anthropic_transport(url, headers, payload, timeout):
            captured["anthropic"] = payload
            return {
                "id": "msg_mm",
                "model": "m",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": '{"category":"手机"}'}],
                "usage": {},
            }

        anthropic = AnthropicProvider(
            "secret", "test-claude", "https://api.anthropic.test", transport=anthropic_transport
        )
        await anthropic.complete([message], json_schema=SCHEMA)
        content = captured["anthropic"]["messages"][-1]["content"]
        self.assertEqual(content[0], {"type": "text", "text": "看图打分"})
        self.assertEqual(
            content[1],
            {"type": "image", "source": {"type": "url", "url": "https://img.test/a.jpg"}},
        )

    async def test_deepseek_and_glm_use_chat_completions(self):
        called_urls = []

        def transport(url, headers, payload, timeout):
            called_urls.append(url)
            return {
                "id": "chat_1",
                "model": payload["model"],
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            }

        for provider_name, base_url in [
            ("deepseek", "https://api.deepseek.test"),
            ("glm", "https://api.glm.test/v4"),
        ]:
            provider = OpenAICompatibleProvider(
                provider_name, "secret", "test-model", base_url, transport=transport
            )
            result = await provider.complete([LLMMessage("user", "hi")])
            self.assertEqual(result.provider, provider_name)
        self.assertEqual(
            called_urls,
            [
                "https://api.deepseek.test/chat/completions",
                "https://api.glm.test/v4/chat/completions",
            ],
        )


class ConfigTests(unittest.TestCase):
    def test_detects_credentials_for_auto_mode(self):
        self.assertTrue(has_llm_credentials({"EVIPICK_LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "secret"}))
        self.assertTrue(has_llm_credentials({"EVIPICK_LLM_PROVIDER": "glm", "ZHIPUAI_API_KEY": "secret"}))
        self.assertFalse(has_llm_credentials({"EVIPICK_LLM_PROVIDER": "anthropic"}))

    def test_loads_each_supported_provider(self):
        keys = {
            "openai": "OPENAI_API_KEY",
            "deepseek": "DEEPSEEK_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "glm": "GLM_API_KEY",
        }
        for name, key_name in keys.items():
            config = load_llm_config({"EVIPICK_LLM_PROVIDER": name, key_name: "secret"})
            provider = create_provider(config)
            self.assertEqual(provider.provider_name, name)

    def test_missing_key_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "missing API key"):
            load_llm_config({"EVIPICK_LLM_PROVIDER": "deepseek"})

    def test_non_https_base_url_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            LLMConfig("glm", "secret", "glm-test", "http://localhost")


if __name__ == "__main__":
    unittest.main()
