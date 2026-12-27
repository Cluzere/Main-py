import ast
import asyncio
import logging
import unittest
from pathlib import Path

SOURCE = Path(__file__).parents[1] / "revisi_audit_final_main.py"
SOURCE_TEXT = SOURCE.read_text(encoding="utf-8")
TREE = ast.parse(SOURCE_TEXT)


def load_progress_class(editor):
    node = next(
        item for item in TREE.body
        if isinstance(item, ast.ClassDef) and item.name == "LiveResponseProgress"
    )
    module = ast.Module(body=[node], type_ignores=[])
    ast.fix_missing_locations(module)
    splitter_node = next(
        item for item in TREE.body
        if isinstance(item, ast.FunctionDef) and item.name == "split_discord_chunks"
    )
    splitter_module = ast.Module(body=[splitter_node], type_ignores=[])
    ast.fix_missing_locations(splitter_module)
    namespace = {
        "asyncio": asyncio,
        "logging": logging,
        "edit_turn_status_message": editor,
        "DISCORD_MSG_CHUNK_LIMIT": 1900,
    }
    exec(compile(splitter_module, str(SOURCE), "exec"), namespace)
    namespace["split_discord_chunks"] = namespace["split_discord_chunks"]
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace["LiveResponseProgress"]


def load_lock_helper(editor):
    node = next(
        item for item in TREE.body
        if isinstance(item, ast.AsyncFunctionDef) and item.name == "acquire_lock_with_heartbeat"
    )
    module = ast.Module(body=[node], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {"asyncio": asyncio, "edit_turn_status_message": editor}
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace["acquire_lock_with_heartbeat"]


class LiveStreamProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_rapid_deltas_are_coalesced_to_latest_text(self):
        edits = []

        async def editor(target, *, stage, content):
            edits.append((stage, content))
            return True

        progress_type = load_progress_class(editor)
        loop = asyncio.get_running_loop()
        progress = progress_type(
            object(), started_at=loop.time(), status_text="thinking",
            interval=0.05, heartbeat_interval=1.0,
        )
        task = asyncio.create_task(progress.run())
        progress.update("first")
        await asyncio.sleep(0.01)
        progress.update("latest complete prefix")
        await asyncio.sleep(0.09)
        progress.stop()
        await task

        self.assertTrue(any(
            stage == "answer_stream_delta" and content == "latest complete prefix ▌"
            for stage, content in edits
        ))
        self.assertEqual(edits[-1][1], "latest complete prefix")
        self.assertFalse(any(content == "first ▌" for _stage, content in edits))

    async def test_long_response_streams_into_new_blocks_before_completion(self):
        edits = []
        registry = {}

        class Message:
            def __init__(self, channel, message_id, content):
                self.channel = channel
                self.id = message_id
                self.content = content

            async def edit(self, *, content):
                self.content = content

            async def delete(self):
                self.content = ""

        class Channel:
            def __init__(self):
                self.messages = []

            async def send(self, content):
                message = Message(self, len(self.messages) + 2, content)
                self.messages.append(message)
                return message

        class Target:
            def __init__(self):
                self.id = 1
                self.channel = Channel()
                self.content = ""

        async def editor(target, *, stage, content):
            edits.append((stage, content))
            if hasattr(target, "content"):
                target.content = content
            return True

        target = Target()
        progress_type = load_progress_class(editor)
        loop = asyncio.get_running_loop()
        progress = progress_type(
            target, started_at=loop.time(), status_text="thinking",
            delivery_registry=registry, interval=0.02, heartbeat_interval=1.0,
        )
        task = asyncio.create_task(progress.run())
        long_text = ("a" * 1900) + ("b" * 150)
        progress.update(long_text)
        await asyncio.sleep(0.08)
        self.assertIn(1, registry)
        self.assertEqual(len(registry[1]), 2)
        self.assertEqual(len(registry[1][0].content), 1900)
        self.assertEqual(registry[1][1].content, "b" * 150 + " ▌")
        progress.stop("done")
        await task
        self.assertEqual(registry[1][1].content, "b" * 150)

    async def test_quiet_model_emits_heartbeat_without_stream_tokens(self):
        edits = []

        async def editor(target, *, stage, content):
            edits.append((stage, content))
            return True

        progress_type = load_progress_class(editor)
        loop = asyncio.get_running_loop()
        progress = progress_type(
            object(), started_at=loop.time(), status_text="💭 thinking",
            interval=0.05, heartbeat_interval=0.05,
        )
        task = asyncio.create_task(progress.run())
        await asyncio.sleep(0.09)
        progress.stop()
        await task

        self.assertTrue(edits)
        self.assertEqual(edits[0][0], "answer_stream_heartbeat")
        self.assertIn("thinking", edits[0][1])

    async def test_partial_stream_pause_creates_separate_status_block(self):
        target_edits = []

        class StatusMessage:
            def __init__(self, content):
                self.content = content

            async def edit(self, *, content):
                self.content = content

        class Channel:
            def __init__(self):
                self.messages = []

            async def send(self, content):
                message = StatusMessage(content)
                self.messages.append(message)
                return message

        class Target:
            def __init__(self):
                self.channel = Channel()

        async def editor(target, *, stage, content):
            target_edits.append((stage, content))
            if hasattr(target, "content"):
                target.content = content
            return True

        target = Target()
        progress_type = load_progress_class(editor)
        loop = asyncio.get_running_loop()
        progress = progress_type(
            target, started_at=loop.time(), status_text="thinking",
            interval=0.02, heartbeat_interval=0.05,
        )
        task = asyncio.create_task(progress.run())
        progress.update("partial answer that must remain visible")
        await asyncio.sleep(0.25)
        self.assertTrue(target.channel.messages)
        self.assertIn("Menunggu kelanjutan", target.channel.messages[0].content)
        self.assertTrue(any(stage == "answer_stream_delta" for stage, _ in target_edits))
        progress.stop("stream completed")
        await task
        self.assertEqual(target.channel.messages[0].content, "stream completed")

    async def test_queue_lock_wait_emits_progress_without_blocking_acquisition(self):
        edits = []

        async def editor(target, *, stage, content):
            edits.append((stage, content))
            return True

        acquire = load_lock_helper(editor)
        lock = asyncio.Lock()
        await lock.acquire()
        task = asyncio.create_task(
            acquire(
                lock, object(), timeout=1.0, stage="ingress_queue_heartbeat",
                label="waiting", heartbeat_interval=0.02,
            )
        )
        await asyncio.sleep(0.06)
        lock.release()
        self.assertTrue(await task)
        self.assertTrue(edits)
        self.assertEqual(edits[0][0], "ingress_queue_heartbeat")
        self.assertIn("waiting", edits[0][1])

    def test_sse_delta_handler_never_awaits_discord_edit(self):
        start = SOURCE_TEXT.index('elif etype == "response.output_text.delta":')
        end = SOURCE_TEXT.index('elif etype == "response.output_item.done":', start)
        delta_handler = SOURCE_TEXT[start:end]
        self.assertIn("live_progress.update(cleaned_live)", delta_handler)
        self.assertIn("if not file_generation and live_progress is not None and cleaned_live:", delta_handler)
        self.assertNotIn("now - last_edit >= 0.8", delta_handler)

    def test_resume_uses_a_new_control_message_and_preserves_old_blocks(self):
        start = SOURCE_TEXT.index('async def resume_button(self, interaction: discord.Interaction')
        end = SOURCE_TEXT.index("\n\nclass AIResponseView", start)
        resume_handler = SOURCE_TEXT[start:end]
        self.assertIn("interaction.followup.send(", resume_handler)
        self.assertIn('await interaction.message.edit(view=None)', resume_handler)
        self.assertIn("interaction.channel.send(", resume_handler)
        self.assertIn("view=response_view if is_last else None", resume_handler)
        self.assertIn('checkpoint["message_id"] = int(resume_status.id)', resume_handler)
        self.assertNotIn("interaction.message.edit(content=chunks[0]", resume_handler)

    def test_partial_stream_is_split_from_new_resume_control_block(self):
        self.assertIn("partial_chunks = split_discord_chunks", SOURCE_TEXT)
        self.assertIn("error_control = await target_channel.send(err_msg)", SOURCE_TEXT)
        self.assertIn('checkpoint["message_id"] = int(error_control.id)', SOURCE_TEXT)
        self.assertIn("async with bot.ingress_lock(_scope_key, status_message=_ingress_status)", SOURCE_TEXT)
        self.assertIn('stage="ingress_queue_heartbeat"', SOURCE_TEXT)
        self.assertIn('stage="conversation_queue_heartbeat"', SOURCE_TEXT)
        self.assertIn('stage="gwm_queue_heartbeat"', SOURCE_TEXT)
        self.assertIn("self.live_stream_deliveries.pop(int(status_msg.id), [])", SOURCE_TEXT)
        self.assertIn("self.bot_instance.live_stream_deliveries.pop(int(resume_status.id), [])", SOURCE_TEXT)
        self.assertIn('MAX_QUEUE_PENDING_PER_SCOPE = _env_int_capped("MAX_QUEUE_PENDING_PER_SCOPE", 5, minimum=1, maximum=5)', SOURCE_TEXT)
        self.assertIn('QUEUE_WAIT_TIMEOUT_SECONDS = min(180.0, _env_float("QUEUE_WAIT_TIMEOUT_SECONDS", 180.0, minimum=1.0))', SOURCE_TEXT)

    def test_resume_checkpoints_each_successful_github_read(self):
        self.assertIn('checkpoint["extra_input"] = history', SOURCE_TEXT)
        self.assertIn('checkpoint["github_pending_calls"] = remaining_pending_calls', SOURCE_TEXT)
        self.assertIn("remaining_pending_calls = [", SOURCE_TEXT)
        self.assertIn("await self.bot_instance.save_memory()", SOURCE_TEXT)


if __name__ == "__main__":
    unittest.main()
