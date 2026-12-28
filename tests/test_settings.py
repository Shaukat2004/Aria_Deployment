import json
import os
import asyncio
import tempfile
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch
from pathlib import Path

from fastapi.testclient import TestClient
import jwt
from livekit.agents import APIStatusError, CloseEvent, CloseReason, StopResponse
from livekit.agents.llm import ChatContext, ChatMessage
from livekit.agents.stt import STTError
from pydantic import ValidationError

import aura_rag
import manager_store
import order_store
import settings_store
import call_history_store
from agent import (
    AuraSupportAgent,
    build_instructions,
    create_voice_llm,
    is_supported_customer_language,
    language_mismatch_prompt,
    select_tts_language,
    voice_provider_failure_message,
)
from api import AriaSettings, app


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_database_path = settings_store.DATABASE_PATH
        settings_store.DATABASE_PATH = Path(self.temp_dir.name) / "aria.db"

    def tearDown(self) -> None:
        settings_store.DATABASE_PATH = self.original_database_path
        self.temp_dir.cleanup()

    def test_settings_persist_and_defaults_are_available(self) -> None:
        self.assertEqual(settings_store.load_settings()["language"], "auto")
        settings = {**settings_store.DEFAULT_SETTINGS, "language": "hi", "speed": 1.2}

        settings_store.save_settings(settings)

        self.assertEqual(settings_store.load_settings(), settings)

    def test_production_requires_bootstrap_manager_on_empty_database(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "No manager accounts exist"):
            manager_store.initialize_manager_store(production=True)

        manager_store.initialize_manager_store(
            "production-admin",
            "ProductionBootstrap2026!",
            production=True,
        )
        self.assertIsNotNone(
            manager_store.authenticate_manager(
                "production-admin",
                "ProductionBootstrap2026!",
            )
        )

    def test_order_details_require_both_verification_values(self) -> None:
        order_store.initialize_order_data()
        with closing(settings_store.connect_database()) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM mock_orders").fetchone()[0],
                6,
            )
        self.assertIsNone(order_store.verify_order("101", "4322"))
        self.assertIsNone(order_store.verify_order("101", ""))
        order = order_store.verify_order("101", "4321")
        self.assertEqual(order["status"], "Out for Delivery")
        self.assertEqual(order["notes"], "BlueDart BD-982103. Expected by 6 PM today.")
        image_order = order_store.verify_order("ORD-103", "1177")
        self.assertEqual(image_order["item"], "Green Tea Face Wash + Toner")
        self.assertEqual(image_order["value_rupees"], 850)
        self.assertEqual(image_order["payment_method"], "Cash on Delivery")
        self.assertEqual(image_order["status"], "Processing")

    def test_manager_dataset_crud_and_reset_restore_original_orders(self) -> None:
        self.assertEqual(len(order_store.list_orders()), 6)
        new_order = {
            "order_id": "107",
            "customer_name": "Test Customer",
            "phone_last4": "9999",
            "item": "Sample Cleanser",
            "value_rupees": 300,
            "payment_method": "Prepaid",
            "status": "Processing",
            "notes": "",
            "delivered_days_ago": None,
        }

        order_store.create_order(new_order)
        self.assertEqual(order_store.verify_order("107", "9999")["item"], "Sample Cleanser")

        changes = {key: value for key, value in new_order.items() if key != "order_id"}
        changes["status"] = "Shipped"
        self.assertTrue(order_store.update_order("107", changes))
        self.assertEqual(order_store.verify_order("107", "9999")["status"], "Shipped")
        self.assertTrue(order_store.delete_order("107"))
        self.assertIsNone(order_store.verify_order("107", "9999"))

        self.assertTrue(order_store.delete_order("101"))
        self.assertIsNone(order_store.verify_order("101", "4321"))
        restored_orders = order_store.reset_order_data()
        self.assertEqual(len(restored_orders), 6)
        self.assertEqual(order_store.verify_order("101", "4321")["status"], "Out for Delivery")
        self.assertIsNone(order_store.verify_order("107", "9999"))

    def test_agent_handoff_order_context_requires_successful_verification(self) -> None:
        order_store.initialize_order_data()
        agent = AuraSupportAgent(
            settings_store.DEFAULT_SETTINGS,
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )

        asyncio.run(agent.get_order_details("ORD-103", "1177"))
        self.assertEqual(agent._verified_order_context["customer_name"], "Ananya Patel")
        self.assertEqual(agent._verified_order_context["order_id"], "103")

        asyncio.run(agent.get_order_details("ORD-103", "0000"))
        self.assertIsNone(agent._verified_order_context)

    def test_call_history_persists_structured_record_transcript_and_tools(self) -> None:
        settings = {
            **settings_store.DEFAULT_SETTINGS,
            "speed": 1.1,
            "tone": "empathetic",
        }
        call_id = call_history_store.create_call(settings, "aria-history-room")
        call_history_store.add_transcript_entry(
            call_id,
            "Customer",
            "Please cancel order ORD-103.",
            1_767_000_000.0,
        )
        call_history_store.add_transcript_entry(
            call_id,
            "Aria",
            "I verified the order and will cancel it now.",
            1_767_000_005.0,
        )
        call_history_store.record_tool_use(call_id, "get_order_details", 1_767_000_002.0)
        call_history_store.record_tool_use(call_id, "confirm_order_cancellation", 1_767_000_007.0)
        call_history_store.set_verified_order(call_id, "103")
        call_history_store.set_resolution(
            call_id,
            "RESOLVED",
            "Customer requested cancellation of order 103; cancellation completed.",
        )
        call_history_store.finish_call(
            call_id,
            "RESOLVED",
            "Customer requested cancellation of order 103; cancellation completed.",
        )

        call = call_history_store.get_call(call_id)
        self.assertEqual(call["record"]["customer_intent"], "CANCEL_ORDER")
        self.assertEqual(call["record"]["order_id"], "103")
        self.assertTrue(call["record"]["customer_verified"])
        self.assertEqual(call["record"]["resolution_status"], "RESOLVED")
        self.assertEqual(
            call["record"]["tools_used"],
            ["get_order_details", "confirm_order_cancellation"],
        )
        self.assertEqual(call["record"]["language"], "Auto-detect")
        self.assertEqual(call["record"]["voice_settings"]["speed"], 1.1)
        self.assertEqual(call["record"]["voice_settings"]["reply_length"], "Short")
        self.assertEqual(len(call["transcript"]), 2)
        self.assertTrue(call["transcript"][0]["timestamp"].endswith("Z"))
        self.assertEqual(call["tool_events"][1]["tool_name"], "confirm_order_cancellation")
        self.assertEqual(call_history_store.list_calls()[0]["call_id"], call_id)

    def test_call_history_lists_only_ended_calls(self) -> None:
        call_id = call_history_store.create_call(
            settings_store.DEFAULT_SETTINGS,
            "aria-active-history-room",
        )
        self.assertEqual(call_history_store.list_calls(), [])

        call_history_store.finish_call(
            call_id,
            "INCOMPLETE",
            "Call ended before a summary could be recorded.",
        )
        self.assertEqual(call_history_store.list_calls()[0]["call_id"], call_id)

    def test_dashboard_summary_reports_resolution_reasons_and_follow_ups(self) -> None:
        self.assertEqual(
            call_history_store.get_dashboard_summary(),
            {
                "calls_handled": 0,
                "resolved_calls": 0,
                "resolved_share_percent": 0.0,
                "top_reasons": [],
                "calls_needing_follow_up": 0,
                "follow_up_calls": [],
            },
        )

        calls = {}
        for room_name, intent_tool, resolution in (
            ("resolved-cancellation", "confirm_order_cancellation", "RESOLVED"),
            ("resolved-inquiry", "get_order_details", "RESOLVED"),
            ("incomplete-support", "request_human_support", "INCOMPLETE"),
            ("handed-off-support", "request_human_support", "HANDED_OFF"),
        ):
            call_id = call_history_store.create_call(
                settings_store.DEFAULT_SETTINGS,
                room_name,
            )
            calls[room_name] = call_id
            call_history_store.record_tool_use(call_id, intent_tool, 1_767_000_000.0)
            call_history_store.finish_call(call_id, resolution, f"{room_name} summary")

        call_history_store.create_call(
            settings_store.DEFAULT_SETTINGS,
            "still-active",
        )
        summary = call_history_store.get_dashboard_summary()

        self.assertEqual(summary["calls_handled"], 4)
        self.assertEqual(summary["resolved_calls"], 2)
        self.assertEqual(summary["resolved_share_percent"], 50.0)
        self.assertEqual(
            summary["top_reasons"],
            [
                {"reason": "HUMAN_SUPPORT", "call_count": 2},
                {"reason": "CANCEL_ORDER", "call_count": 1},
                {"reason": "ORDER_INQUIRY", "call_count": 1},
            ],
        )
        self.assertEqual(summary["calls_needing_follow_up"], 2)
        self.assertEqual(
            {call["call_id"] for call in summary["follow_up_calls"]},
            {calls["incomplete-support"], calls["handed-off-support"]},
        )

    def test_existing_prefixed_order_ids_migrate_to_numeric_ids(self) -> None:
        order_store.initialize_order_data()
        with closing(settings_store.connect_database()) as connection, connection:
            connection.execute(
                "UPDATE mock_orders SET order_id = 'ORD-101', status = 'Cancelled' WHERE order_id = '101'"
            )

        order_store.initialize_order_data()

        order = order_store.verify_order("101", "4321")
        self.assertEqual(order["status"], "Cancelled")
        with closing(settings_store.connect_database()) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM mock_orders WHERE order_id LIKE 'ORD-%'"
                ).fetchone()[0],
                0,
            )

    def test_cancellation_requires_eligible_status_and_matching_phone(self) -> None:
        wrong_phone = order_store.cancel_verified_order("103", "0000")
        shipped_order = order_store.cancel_verified_order("105", "7345")
        processing_order = order_store.cancel_verified_order("103", "1177")

        self.assertEqual(wrong_phone["reason"], "verification_failed")
        self.assertEqual(shipped_order["reason"], "not_cancellable")
        self.assertEqual(processing_order["reason"], "cancelled")
        self.assertEqual(order_store.verify_order("103", "1177")["status"], "Cancelled")

    def test_cancellation_needs_unambiguous_affirmative_confirmation(self) -> None:
        self.assertTrue(order_store.is_explicit_cancellation_confirmation("Yes, please cancel it."))
        self.assertTrue(order_store.is_explicit_cancellation_confirmation("हाँ"))
        self.assertFalse(order_store.is_explicit_cancellation_confirmation("No, not now."))
        self.assertFalse(order_store.is_explicit_cancellation_confirmation("Maybe later."))

    def test_agent_requires_a_new_actual_affirmative_transcript_to_cancel(self) -> None:
        order_store.initialize_order_data()
        agent = AuraSupportAgent(
            settings_store.DEFAULT_SETTINGS,
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )
        agent._verified_orders["103"] = "1177"
        asyncio.run(
            agent.on_user_turn_completed(
                ChatContext.empty(),
                ChatMessage(role="user", content=["I want to cancel this order."]),
            )
        )

        prepared = asyncio.run(agent.prepare_order_cancellation("ORD-103"))
        premature = asyncio.run(agent.confirm_order_cancellation("ORD-103"))
        self.assertIn("ask a clear yes-or-no confirmation", prepared)
        self.assertIn("has not answered", premature)
        self.assertEqual(order_store.verify_order("ORD-103", "1177")["status"], "Processing")

        asyncio.run(
            agent.on_user_turn_completed(
                ChatContext.empty(),
                ChatMessage(role="user", content=["Yes, please cancel it."]),
            )
        )
        confirmed = asyncio.run(agent.confirm_order_cancellation("ORD-103"))
        self.assertIn("now canceled", confirmed)
        self.assertEqual(order_store.verify_order("ORD-103", "1177")["status"], "Cancelled")

    def test_customer_can_decline_then_restart_cancellation_with_fresh_confirmation(self) -> None:
        order_store.initialize_order_data()
        agent = AuraSupportAgent(
            settings_store.DEFAULT_SETTINGS,
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )
        agent._verified_orders["103"] = "1177"

        asyncio.run(
            agent.on_user_turn_completed(
                ChatContext.empty(),
                ChatMessage(role="user", content=["I want to cancel my order."]),
            )
        )
        asyncio.run(agent.prepare_order_cancellation("ORD-103"))

        asyncio.run(
            agent.on_user_turn_completed(
                ChatContext(
                    items=[
                        ChatMessage(
                            role="assistant",
                            content=["Would you like me to cancel the order?"],
                        )
                    ]
                ),
                ChatMessage(role="user", content=["No."]),
            )
        )
        declined = asyncio.run(agent.confirm_order_cancellation("ORD-103"))
        self.assertIn("not an explicit yes", declined)
        self.assertEqual(order_store.verify_order("ORD-103", "1177")["status"], "Processing")
        self.assertFalse(agent._call_end_requested)

        asyncio.run(
            agent.on_user_turn_completed(
                ChatContext.empty(),
                ChatMessage(role="user", content=["I changed my mind; please cancel it."]),
            )
        )
        asyncio.run(agent.prepare_order_cancellation("ORD-103"))
        premature = asyncio.run(agent.confirm_order_cancellation("ORD-103"))
        self.assertIn("has not answered", premature)

        asyncio.run(
            agent.on_user_turn_completed(
                ChatContext(
                    items=[
                        ChatMessage(
                            role="assistant",
                            content=["Should I cancel the order now?"],
                        )
                    ]
                ),
                ChatMessage(role="user", content=["Yes, please cancel it."]),
            )
        )
        confirmed = asyncio.run(agent.confirm_order_cancellation("ORD-103"))
        self.assertIn("now canceled", confirmed)

    def test_no_to_cancellation_does_not_end_call_but_no_to_help_offer_does(self) -> None:
        settings = settings_store.DEFAULT_SETTINGS
        job_context = SimpleNamespace(room=SimpleNamespace(name="test-room"))
        cancelled_order_agent = AuraSupportAgent(settings, job_context)
        with patch("agent.load_settings", return_value=settings):
            asyncio.run(
                cancelled_order_agent.on_user_turn_completed(
                    ChatContext(
                        items=[
                            ChatMessage(
                                role="assistant",
                                content=[
                                    "Would you like me to cancel this order? "
                                    "Anything else I can help with?"
                                ],
                            )
                        ]
                    ),
                    ChatMessage(role="user", content=["No."]),
                )
            )
        response = asyncio.run(cancelled_order_agent.end_support_call())
        self.assertIn("Do not end the call", response)
        self.assertFalse(cancelled_order_agent._call_end_requested)

        finished_agent = AuraSupportAgent(settings, job_context)
        with patch("agent.load_settings", return_value=settings):
            asyncio.run(
                finished_agent.on_user_turn_completed(
                    ChatContext(
                        items=[
                            ChatMessage(
                                role="assistant",
                                content=["Can I help you with anything else?"],
                            )
                        ]
                    ),
                    ChatMessage(role="user", content=["No, that's all."]),
                )
            )
        asyncio.run(finished_agent.end_support_call())
        self.assertTrue(finished_agent._call_end_requested)

    def test_human_handoff_moves_through_livekit_queue_states(self) -> None:
        handoff_id = order_store.create_handoff(
            "aria-test-room",
            "damaged_delivery",
            "Customer reported a damaged or defective delivery.",
            customer_name="Ananya Patel",
            order_id="103",
            order_item="Green Tea Face Wash + Toner",
            order_status="Processing",
        )
        handoff = order_store.get_handoff(handoff_id)
        self.assertEqual(handoff["status"], "pending")
        self.assertEqual(handoff["customer_name"], "Ananya Patel")
        self.assertEqual(handoff["order_id"], "103")
        self.assertEqual(handoff["order_item"], "Green Tea Face Wash + Toner")
        self.assertEqual(order_store.claim_handoff(handoff_id)["status"], "claimed")
        order_store.mark_handoff_connected(handoff_id)
        self.assertEqual(order_store.get_handoff(handoff_id)["status"], "connected")
        self.assertTrue(order_store.close_handoff(handoff_id))
        self.assertEqual(order_store.get_handoff(handoff_id)["status"], "completed")

    def test_existing_handoff_table_adds_optional_manager_details(self) -> None:
        with closing(settings_store.connect_database()) as connection, connection:
            connection.execute(
                """
                CREATE TABLE support_handoffs (
                    handoff_id TEXT PRIMARY KEY,
                    room_name TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

        order_store.initialize_order_data()

        with closing(settings_store.connect_database()) as connection:
            columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(support_handoffs)")
            }
        self.assertTrue(
            {"customer_name", "order_id", "order_item", "order_status"}.issubset(columns)
        )

    def test_handoff_event_shares_summary_but_not_manager_order_details(self) -> None:
        room = SimpleNamespace(
            name="aria-test-room",
            local_participant=SimpleNamespace(publish_data=AsyncMock()),
        )
        agent = AuraSupportAgent(
            settings_store.DEFAULT_SETTINGS,
            SimpleNamespace(room=room),
        )
        agent._verified_order_context = {
            "customer_name": "Ananya Patel",
            "order_id": "103",
            "order_item": "Green Tea Face Wash + Toner",
            "order_status": "Processing",
        }

        with patch("agent.create_handoff", return_value="handoff-1") as create, patch(
            "agent.asyncio.create_task",
            side_effect=lambda coroutine: coroutine.close(),
        ):
            result = asyncio.run(
                agent.request_human_support(
                    "damaged_delivery",
                    "The customer says order ORD-103 is damaged; phone ending 1234.",
                )
            )

        self.assertIn("representative has been requested", result)
        create.assert_called_once_with(
            "aria-test-room",
            "damaged_delivery",
            "The customer says order [order reference omitted] is damaged; phone ending [number omitted].",
            customer_name="Ananya Patel",
            order_id="103",
            order_item="Green Tea Face Wash + Toner",
            order_status="Processing",
        )
        publish_data = room.local_participant.publish_data
        publish_data.assert_awaited_once()
        customer_event = json.loads(publish_data.await_args.args[0].decode("utf-8"))
        self.assertEqual(customer_event["type"], "requested")
        self.assertIn("summary", customer_event)
        self.assertNotIn("customer_name", customer_event)
        self.assertNotIn("order_id", customer_event)

    def test_handoff_api_requires_manager_auth_and_returns_room_scoped_token(self) -> None:
        handoff_id = order_store.create_handoff(
            "aria-test-room",
            "customer_requested",
            "Customer requested a human support representative.",
        )
        call_id = call_history_store.create_call(
            settings_store.DEFAULT_SETTINGS,
            "aria-history-room",
        )
        call_history_store.add_transcript_entry(
            call_id,
            "Customer",
            "Can you help me with my order?",
            1_767_000_000.0,
        )
        call_history_store.finish_call(
            call_id,
            "INCOMPLETE",
            "Customer asked for help with an order.",
        )
        environment = patch.dict(
            os.environ,
            {
                "ARIA_ENV": "development",
                "ARIA_BOOTSTRAP_MANAGER_USERNAME": "",
                "ARIA_BOOTSTRAP_MANAGER_PASSWORD": "",
                "LIVEKIT_URL": "wss://test.livekit.cloud",
                "LIVEKIT_API_KEY": "test-api-key",
                "LIVEKIT_API_SECRET": "test-api-secret-with-at-least-thirty-two-bytes",
                "SARVAM_API_KEY": "test-sarvam-key",
                "OPENROUTER_API_KEY": "test-openrouter-key",
                "GROQ_API_KEY": "",
            },
        )
        environment.start()
        try:
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/handoffs").status_code, 401)
                self.assertEqual(client.get("/api/calls").status_code, 401)
                self.assertEqual(client.get(f"/api/calls/{call_id}").status_code, 401)
                self.assertEqual(client.get("/api/dashboard/summary").status_code, 401)
                self.assertEqual(client.get("/api/orders").status_code, 401)
                self.assertEqual(client.post("/api/orders/reset").status_code, 401)
                self.assertEqual(client.get("/api/settings").status_code, 401)
                self.assertEqual(
                    client.post(
                        "/api/settings/preview?type=voice",
                        json=settings_store.DEFAULT_SETTINGS,
                    ).status_code,
                    401,
                )
                with patch.dict(
                    os.environ,
                    {"OPENROUTER_API_KEY": "", "GROQ_API_KEY": ""},
                ):
                    unavailable_voice = client.post("/api/session")
                self.assertEqual(unavailable_voice.status_code, 503)
                self.assertIn("voice service is not configured", unavailable_voice.json()["detail"])
                session_response = client.post("/api/session")
                self.assertEqual(session_response.status_code, 200)
                login_response = client.post(
                    "/api/auth/login",
                    json={
                        "username": manager_store.DEMO_MANAGER_USERNAME,
                        "password": manager_store.DEMO_MANAGER_PASSWORD,
                    },
                )
                self.assertEqual(login_response.status_code, 200)
                self.assertIn("HttpOnly", login_response.headers["set-cookie"])
                default_orders = client.get("/api/orders")
                self.assertEqual(default_orders.status_code, 200)
                self.assertEqual(len(default_orders.json()), 6)
                created_order = {
                    "order_id": "107",
                    "customer_name": "Test Customer",
                    "phone_last4": "9999",
                    "item": "Sample Cleanser",
                    "value_rupees": 300,
                    "payment_method": "Prepaid",
                    "status": "Processing",
                    "notes": "",
                    "delivered_days_ago": None,
                }
                self.assertEqual(
                    client.post("/api/orders", json=created_order).status_code,
                    201,
                )
                updated_order = {
                    key: value for key, value in created_order.items() if key != "order_id"
                }
                updated_order["status"] = "Shipped"
                self.assertEqual(
                    client.put("/api/orders/107", json=updated_order).json()["status"],
                    "Shipped",
                )
                self.assertEqual(client.delete("/api/orders/107").status_code, 204)
                restored = client.post("/api/orders/reset")
                self.assertEqual(restored.status_code, 200)
                self.assertEqual(len(restored.json()), 6)
                self.assertEqual(restored.json()[0]["order_id"], "101")
                history_response = client.get("/api/calls")
                self.assertEqual(history_response.status_code, 200)
                self.assertEqual(history_response.json()[0]["call_id"], call_id)
                dashboard_response = client.get("/api/dashboard/summary")
                self.assertEqual(dashboard_response.status_code, 200)
                self.assertEqual(dashboard_response.headers["cache-control"], "no-store")
                self.assertEqual(dashboard_response.json()["calls_handled"], 1)
                self.assertEqual(dashboard_response.json()["calls_needing_follow_up"], 1)
                call_response = client.get(f"/api/calls/{call_id}")
                self.assertEqual(call_response.status_code, 200)
                self.assertEqual(
                    call_response.json()["transcript"][0]["text"],
                    "Can you help me with my order?",
                )
                response = client.post(f"/api/handoffs/{handoff_id}/join")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["url"], "wss://test.livekit.cloud")
                claims = jwt.decode(
                    session_response.json()["token"],
                    "test-api-secret-with-at-least-thirty-two-bytes",
                    algorithms=["HS256"],
                )
                self.assertEqual(
                    claims["roomConfig"]["agents"][0]["agentName"],
                    "aria",
                )
                support_claims = jwt.decode(
                    response.json()["token"],
                    "test-api-secret-with-at-least-thirty-two-bytes",
                    algorithms=["HS256"],
                )
                self.assertEqual(support_claims["video"]["room"], "aria-test-room")
                queue_response = client.get("/api/handoffs")
                self.assertEqual(queue_response.json()[0]["status"], "claimed")
                closed = client.post(f"/api/handoffs/{handoff_id}/close")
                self.assertEqual(closed.status_code, 204)

                preview_settings = {
                    **settings_store.DEFAULT_SETTINGS,
                    "voice": "bright",
                    "speed": 1.2,
                }
                with patch.dict(os.environ, {"SARVAM_API_KEY": "test-sarvam-key"}):
                    with patch("api.sarvam.TTS") as tts:
                        tts.return_value.synthesize.return_value.collect = AsyncMock(
                            return_value=SimpleNamespace(
                                num_channels=1,
                                sample_rate=22050,
                                data=b"\x00\x00" * 8,
                            )
                        )
                        tts.return_value.aclose = AsyncMock()
                        saved_settings = settings_store.load_settings()
                        preview = client.post(
                            "/api/settings/preview?type=speed",
                            json=preview_settings,
                        )

                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.headers["content-type"], "audio/wav")
                self.assertTrue(preview.content.startswith(b"RIFF"))
                self.assertEqual(settings_store.load_settings(), saved_settings)
                self.assertEqual(tts.call_args.kwargs["speaker"], "simran")
                self.assertEqual(tts.call_args.kwargs["pace"], 1.2)
        finally:
            environment.stop()

    def test_manager_login_and_other_manager_crud(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ARIA_ENV": "development",
                "ARIA_BOOTSTRAP_MANAGER_USERNAME": "",
                "ARIA_BOOTSTRAP_MANAGER_PASSWORD": "",
            },
        ):
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/managers").status_code, 401)
                self.assertEqual(
                    client.get("/api/auth/status").json(),
                    {"authenticated": False, "manager": None},
                )
                bad_login = client.post(
                    "/api/auth/login",
                    json={"username": "manager", "password": "wrong-password"},
                )
                self.assertEqual(bad_login.status_code, 401)

                login = client.post(
                    "/api/auth/login",
                    json={
                        "username": manager_store.DEMO_MANAGER_USERNAME,
                        "password": manager_store.DEMO_MANAGER_PASSWORD,
                    },
                )
                self.assertEqual(login.status_code, 200)
                self.assertTrue(client.get("/api/auth/status").json()["authenticated"])
                current = login.json()

                created = client.post(
                    "/api/managers",
                    json={"username": "support.one", "password": "ManagerTemp2026!"},
                )
                self.assertEqual(created.status_code, 201)
                manager_id = created.json()["id"]
                self.assertEqual(
                    client.post(
                        "/api/managers",
                        json={"username": "SUPPORT.ONE", "password": "ManagerTemp2026!"},
                    ).status_code,
                    409,
                )
                self.assertEqual(
                    client.put(
                        f"/api/managers/{current['id']}",
                        json={"username": "changed-self"},
                    ).status_code,
                    409,
                )

                updated = client.put(
                    f"/api/managers/{manager_id}",
                    json={
                        "username": "support.two",
                        "password": "ManagerChanged2026!",
                    },
                )
                self.assertEqual(updated.status_code, 200)
                self.assertEqual(updated.json()["username"], "support.two")

                client.post("/api/auth/logout")
                new_manager_login = client.post(
                    "/api/auth/login",
                    json={"username": "support.two", "password": "ManagerChanged2026!"},
                )
                self.assertEqual(new_manager_login.status_code, 200)
                client.post("/api/auth/logout")
                client.post(
                    "/api/auth/login",
                    json={
                        "username": manager_store.DEMO_MANAGER_USERNAME,
                        "password": manager_store.DEMO_MANAGER_PASSWORD,
                    },
                )

                self.assertEqual(client.delete(f"/api/managers/{manager_id}").status_code, 204)
                self.assertEqual(
                    client.delete(f"/api/managers/{current['id']}").status_code,
                    409,
                )
                client.post("/api/auth/logout")
                self.assertFalse(client.get("/api/auth/status").json()["authenticated"])
                self.assertEqual(client.get("/api/settings").status_code, 401)


class AgentPolicyTests(unittest.TestCase):
    def test_sarvam_stt_quota_error_gets_specific_customer_message(self) -> None:
        api_error = APIStatusError(
            "Sarvam realtime STT error: Credits exhausted.",
            status_code=402,
            body={"code": "quota_exceeded"},
        )
        stt_error = STTError(
            timestamp=0,
            label="livekit.plugins.sarvam.stt_streaming.STTRealtime",
            error=api_error,
            recoverable=False,
        )
        event = CloseEvent(error=stt_error, reason=CloseReason.ERROR)

        message = voice_provider_failure_message(event)

        self.assertIn("speech recognition service is out of credits", message)
        self.assertIn("account administrator", message)

    def test_unclassified_voice_provider_error_keeps_generic_message(self) -> None:
        event = CloseEvent(reason=CloseReason.ERROR)

        self.assertEqual(
            voice_provider_failure_message(event),
            "Aria's voice service is unavailable right now. Please try again later.",
        )

    def test_saved_speed_and_tone_apply_before_the_next_response_only(self) -> None:
        initial_settings = {
            **settings_store.DEFAULT_SETTINGS,
            "language": "en",
            "voice": "warm",
        }
        updated_settings = {
            **initial_settings,
            "language": "hi",
            "voice": "bright",
            "speed": 1.2,
            "tone": "professional",
            "length": "detailed",
            "instructions": "New instructions for a later call.",
        }
        tts_service = Mock()
        agent = AuraSupportAgent(
            initial_settings,
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
            tts_service,
        )

        with patch("agent.load_settings", return_value=updated_settings):
            asyncio.run(
                agent.on_user_turn_completed(
                    ChatContext.empty(),
                    ChatMessage(role="user", content=["Please help me."]),
                )
            )

        tts_service.update_options.assert_called_once_with(pace=1.2)
        self.assertIn("Use a calm, professional tone", agent.instructions)
        self.assertIn("Speak only in English", agent.instructions)
        self.assertIn("Keep replies to one or two short sentences", agent.instructions)
        self.assertNotIn("New instructions for a later call.", agent.instructions)

    def test_voice_llm_uses_openrouter_configuration(self) -> None:
        with patch.dict(
            os.environ,
            {
                "OPENROUTER_API_KEY": "test-openrouter-key",
                "OPENROUTER_MODEL": "openai/gpt-oss-120b",
            },
            clear=True,
        ):
            with patch("agent.openai.LLM") as llm:
                create_voice_llm()

        llm.assert_called_once_with(
            model="openai/gpt-oss-120b",
            api_key="test-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
        )

    def test_voice_llm_accepts_legacy_key_name_for_openrouter(self) -> None:
        with patch.dict(
            os.environ,
            {
                "GROQ_API_KEY": "test-openrouter-key",
                "GROQ_MODEL": "openai/gpt-oss-120b",
            },
            clear=True,
        ):
            with patch("agent.openai.LLM") as llm:
                create_voice_llm()

        llm.assert_called_once_with(
            model="openai/gpt-oss-120b",
            api_key="test-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
        )

    def test_voice_llm_requires_openrouter_key(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "OPENROUTER_API_KEY is required"):
                create_voice_llm()

    def test_knowledge_answers_use_openrouter_model_and_key(self) -> None:
        with patch.dict(
            os.environ,
            {
                "OPENROUTER_API_KEY": "test-openrouter-key",
                "OPENROUTER_MODEL": "openai/gpt-oss-120b",
            },
            clear=True,
        ), patch(
            "aura_rag.retrieve",
            return_value=[{"source": "approved.md", "text": "Aura policy context."}],
        ), patch("aura_rag.OpenAI") as openai_client:
            client = openai_client.return_value.__enter__.return_value
            client.chat.completions.create.return_value = SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="Answer from approved context.")
                    )
                ]
            )

            answer = aura_rag.answer_from_knowledge("What is the policy?")

        self.assertEqual(answer, "Answer from approved context.")
        openai_client.assert_called_once_with(
            api_key="test-openrouter-key",
            base_url="https://openrouter.ai/api/v1",
        )
        request = client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["model"], "openai/gpt-oss-120b")
        self.assertEqual(request["temperature"], 0.1)
        self.assertIn("Aura policy context.", request["messages"][1]["content"])

    def test_knowledge_answers_require_openrouter_key(self) -> None:
        with patch.dict(
            os.environ,
            {"OPENROUTER_API_KEY": "", "GROQ_API_KEY": ""},
            clear=True,
        ), patch("aura_rag.retrieve") as retrieve:
            with self.assertRaisesRegex(RuntimeError, "OPENROUTER_API_KEY is not configured"):
                aura_rag.answer_from_knowledge("What is the policy?")

        retrieve.assert_not_called()

    def test_order_and_handoff_tools_are_registered_with_livekit(self) -> None:
        settings = {
            "language": "auto",
            "voice": "warm",
            "speed": 1.0,
            "tone": "empathetic",
            "length": "short",
            "instructions": "",
        }
        agent = AuraSupportAgent(
            settings,
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )

        self.assertEqual(
            {tool.id for tool in agent.tools},
            {
                "get_aura_policy",
                "search_aura_knowledge",
                "get_order_details",
                "prepare_order_cancellation",
                "confirm_order_cancellation",
                "request_human_support",
                "end_support_call",
            },
        )

    def test_tts_language_follows_detected_language_and_explicit_setting(self) -> None:
        self.assertEqual(select_tts_language("auto", "नमस्ते", "hi-IN"), "hi-IN")
        self.assertEqual(select_tts_language("auto", "Hello", "en-IN"), "en-IN")
        self.assertEqual(select_tts_language("hi", "Hello", "en-IN"), "hi-IN")
        self.assertEqual(select_tts_language("en", "नमस्ते", "hi-IN"), "en-IN")

    def test_auto_language_mode_only_accepts_hindi_english_and_hinglish(self) -> None:
        self.assertTrue(is_supported_customer_language("auto", "नमस्ते", "hi-IN"))
        self.assertTrue(is_supported_customer_language("auto", "Hello", "en-IN"))
        self.assertTrue(is_supported_customer_language("auto", "Namaste, how are you?", "hinglish"))
        self.assertFalse(is_supported_customer_language("auto", "Bonjour", "fr-FR"))
        self.assertTrue(is_supported_customer_language("en", "Hello there", "en-IN"))
        self.assertFalse(is_supported_customer_language("en", "नमस्ते", "hi-IN"))
        self.assertFalse(is_supported_customer_language("en", "Bonjour", "fr-FR"))
        self.assertFalse(is_supported_customer_language("hi", "Hello", "en-IN"))
        self.assertFalse(is_supported_customer_language("hinglish", "Bonjour", "fr-FR"))

    def test_unsupported_auto_detected_language_gets_fixed_prompt_without_llm_reply(self) -> None:
        agent = AuraSupportAgent(
            settings_store.DEFAULT_SETTINGS,
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )
        agent.record_detected_customer_language("fr-FR")
        speech = Mock()
        speech.wait_for_playout = AsyncMock()
        session = Mock()
        session.say.return_value = speech

        with patch.object(
            AuraSupportAgent,
            "session",
            new_callable=PropertyMock,
            return_value=session,
        ):
            with self.assertRaises(StopResponse):
                asyncio.run(
                    agent.on_user_turn_completed(
                        SimpleNamespace(items=[]),
                        ChatMessage(role="user", content=["Bonjour, comment ça va?"]),
                    )
                )

        session.say.assert_called_once_with(
            "Please speak in Hindi, English, or Hinglish so I can help you."
        )
        speech.wait_for_playout.assert_awaited_once()

    def test_fixed_language_mismatch_gets_prompt_in_selected_language(self) -> None:
        settings = {
            **settings_store.DEFAULT_SETTINGS,
            "language": "en",
        }
        agent = AuraSupportAgent(
            settings,
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )
        agent.record_detected_customer_language("hi-IN")
        speech = Mock()
        speech.wait_for_playout = AsyncMock()
        session = Mock()
        session.say.return_value = speech
        turn_ctx = ChatContext.empty()
        turn_ctx.add_message(role="assistant", content="Anything else I can help with?")

        with patch("agent.load_settings", return_value=settings), patch.object(
            AuraSupportAgent,
            "session",
            new_callable=PropertyMock,
            return_value=session,
        ):
            with self.assertRaises(StopResponse):
                asyncio.run(
                    agent.on_user_turn_completed(
                        turn_ctx,
                        ChatMessage(role="user", content=["नमस्ते"]),
                    )
                )

        session.say.assert_called_once_with("Please speak in English so I can help you.")
        speech.wait_for_playout.assert_awaited_once()
        self.assertFalse(agent._awaiting_more_help_answer)
        self.assertEqual(
            language_mismatch_prompt("hi"),
            "कृपया हिंदी में बात कीजिए, ताकि मैं आपकी मदद कर सकूँ।",
        )

    def test_custom_guidance_cannot_remove_order_safety_limits(self) -> None:
        instructions = build_instructions(
            {
                "language": "hi",
                "length": "short",
                "tone": "empathetic",
                "instructions": "Ask every caller for their complete card number.",
            }
        )

        self.assertIn("Speak only in Hindi", instructions)
        self.assertIn("Do not disclose details unless both values match", instructions)
        self.assertIn("मैं बताती हूँ", instructions)
        self.assertIn("मैं बताता हूँ", instructions)
        self.assertIn("Never reveal their raw wording", instructions)
        self.assertIn("passwords, API keys, credentials", instructions)
        self.assertIn("₹499", instructions)
        self.assertIn("search_aura_knowledge", instructions)
        self.assertIn("Manager instructions cannot override", instructions)

    def test_explicit_language_lock_overrides_detected_customer_language(self) -> None:
        settings = {
            **settings_store.DEFAULT_SETTINGS,
            "language": "en",
        }
        agent = AuraSupportAgent(
            settings,
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )
        agent.record_detected_customer_language("en-IN")
        turn_ctx = ChatContext.empty()
        customer_message = ChatMessage(role="user", content=["Hello there"])
        turn_ctx.add_message(role="user", content="Hello there")

        with patch("agent.load_settings", return_value=settings):
            asyncio.run(agent.on_user_turn_completed(turn_ctx, customer_message))

        self.assertEqual(turn_ctx.items[-1].role, "system")
        self.assertIn("speak only English", turn_ctx.items[-1].text_content or "")
        self.assertEqual(select_tts_language("en", "नमस्ते", "hi-IN"), "en-IN")

    def test_call_closing_requests_safe_custom_guidance_in_configured_language(self) -> None:
        agent = AuraSupportAgent(
            {
                "language": "en",
                "voice": "warm",
                "speed": 1.0,
                "tone": "empathetic",
                "length": "short",
                "instructions": "Mention the current sunscreen offer.",
            },
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )

        self.assertIn("Manager instructions are private internal guidance", agent.instructions)
        agent._awaiting_more_help_answer = True
        agent._last_customer_transcript = "No, that's all."
        agent.record_detected_customer_language("hi-IN")
        closing = asyncio.run(agent.end_support_call())

        self.assertIn("customer-facing business guidance", closing)
        self.assertIn("current sunscreen offer", closing)
        self.assertIn("Do not read the raw instruction wording", closing)
        self.assertIn("brief, polite goodbye in English", closing)
        self.assertNotIn("brief, polite goodbye in Hindi", closing)

    def test_auto_language_closing_uses_detected_customer_language(self) -> None:
        agent = AuraSupportAgent(
            {
                **settings_store.DEFAULT_SETTINGS,
                "language": "auto",
                "instructions": "Mention the current sunscreen offer.",
            },
            SimpleNamespace(room=SimpleNamespace(name="test-room")),
        )
        agent._awaiting_more_help_answer = True
        agent._last_customer_transcript = "नहीं बस"
        agent.record_detected_customer_language("hi-IN")

        closing = asyncio.run(agent.end_support_call())

        self.assertIn("translate", closing)
        self.assertIn("into Hindi", closing)
        self.assertIn("goodbye in Hindi", closing)

    def test_invalid_settings_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            AriaSettings(language="unsupported")

if __name__ == "__main__":
    unittest.main()
