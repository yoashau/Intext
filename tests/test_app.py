import os
import sys
import tempfile
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from intext.app import App
from intext.config import Settings, load_settings, save_settings
from intext.translate import Translation


class AppTests(unittest.TestCase):
    def test_command_line_translation_closes_network_resources_on_success_or_error(self):
        import io
        from intext.__main__ import main
        from intext.translate import TranslationError
        for fails in (False, True):
            with self.subTest(fails=fails):
                instance = Mock()
                if fails:
                    instance.translate_text.side_effect = TranslationError('请求超时')
                else:
                    instance.translate_text.return_value = SimpleNamespace(text='译文')
                with patch('intext.app.App', return_value=instance), \
                     patch('sys.stdout', io.StringIO()), patch('sys.stderr', io.StringIO()):
                    self.assertEqual(main(['--text', 'source']), 1 if fails else 0)
                instance._http.close.assert_called_once_with()

    def test_reopening_a_native_window_restores_browser_keyboard_focus(self):
        native = Mock()
        native.Handle.ToInt64.return_value = 123
        window = SimpleNamespace(native=native)
        control = Mock()
        platform = SimpleNamespace(foreground=Mock())
        with patch.dict(sys.modules, {'intext.platform_win': platform}), \
             patch.object(self.app, '_webview_control', return_value=control), \
             patch.object(self.app, '_sync_taskbar'), \
             patch.object(self.app, '_reset_tooltip'):
            App._show_native(self.app, window)
            App._hide_native(self.app, window)
            App._show_native(self.app, window)
        self.assertEqual(control.Focus.call_count, 2)
        self.assertEqual(platform.foreground.call_count, 2)

    def test_damaged_cache_does_not_prevent_startup_or_session_reuse(self):
        # Use a separate directory from this test's existing App connection.
        path = Path(os.environ['APPDATA']) / 'Intext' / 'damaged.sqlite'
        path.write_bytes(b'not a sqlite database')
        from intext.cache import SqliteCache

        with patch('intext.app.SqliteCache', side_effect=lambda _: SqliteCache(path)), \
             patch('intext.app.log_error') as log:
            app = App(Settings(model='m'))
        provider = Mock()
        provider.translate.return_value = '译文'
        with patch('intext.app.OpenAICompatibleProvider', return_value=provider):
            self.assertFalse(app.translate_text('hello').cached)
            self.assertTrue(app.translate_text('hello').cached)
        provider.translate.assert_called_once()
        log.assert_called_once()
        self.assertEqual(path.read_bytes(), b'not a sqlite database')
        # Windows refuses the rename if failed SQLite initialization leaked a handle.
        backup = path.with_name('damaged-backup.sqlite')
        path.rename(backup)
        self.assertEqual(backup.read_bytes(), b'not a sqlite database')

    def test_reopening_settings_preserves_the_pages_pending_edits(self):
        window = SimpleNamespace(native=SimpleNamespace(Visible=True))
        self.app._settings_window = window
        control = Mock()
        with patch.object(self.app, '_shape_settings'), \
             patch.object(self.app, '_webview_control', return_value=control):
            self.app.open_settings()
        self.assertFalse(window._intext_keep_hidden)
        self.assertIn('show', self.calls)
        control.ExecuteScriptAsync.assert_not_called()

    def test_settings_request_before_native_window_exists_is_applied_when_loaded(self):
        from intext.app import _on_settings_loaded

        self.app._settings_window = SimpleNamespace(native=None, _intext_keep_hidden=True)
        self.app._on_ui = lambda window, callback: callback() if window.native is not None else None
        with patch.object(self.app, '_shape_settings'), patch.object(self.app, '_run_js'), \
             patch.object(self.app, 'settings_payload', return_value={}):
            self.app.open_settings()
            self.assertEqual(self.calls, [])
            self.app._settings_window.native = SimpleNamespace(Visible=False)
            _on_settings_loaded(self.app, settings_only=False, silent=True)()
        self.assertTrue(self.app._settings_requested)
        self.assertFalse(self.app._settings_window._intext_keep_hidden)
        self.assertIn('show', self.calls)

    def test_older_queued_settings_visibility_cannot_override_a_reopen(self):
        self.app._popup.native.Visible = False
        self.app._settings_window = SimpleNamespace(native=SimpleNamespace(Visible=True))
        queue = []
        self.app._on_ui = lambda _window, callback: queue.append(callback)
        with patch.object(self.app, '_shape_settings'):
            self.app.hide_settings()
            self.app.open_settings()
            queue[0]()
            queue[1]()
        self.assertNotIn('hide', self.calls)
        self.assertEqual(self.calls.count('show'), 1)

    def test_screenshot_language_changes_reuse_cache_but_retry_refreshes(self):
        self.app._last_shot = object()
        self.app._shot_context = Settings(model='m', source='en', shot_input='image')
        with patch.object(self.app, '_start_shot') as start:
            self.app.set_languages({'source': 'en', 'target': 'ja'})
            self.assertEqual(start.call_args.args[1].target, 'ja')
            self.assertTrue(start.call_args.kwargs['use_cache'])
            self.app.retry()
            self.assertFalse(start.call_args.kwargs['use_cache'])

    def test_tooltip_bridge_failure_does_not_block_show_or_hide(self):
        native = Mock(TopMost=False)
        native.Handle.ToInt64.return_value = 123
        window = SimpleNamespace(native=native)
        self.app._settings_window = window
        control = Mock()
        control.ExecuteScriptAsync.side_effect = RuntimeError('WebView is not ready')
        platform = SimpleNamespace(foreground=Mock())
        with patch.dict(sys.modules, {'intext.platform_win': platform}), \
             patch.object(self.app, '_webview_control', return_value=control), \
             patch.object(self.app, '_hide_settings_frame'), \
             patch('intext.app.log_error'):
            App._show_native(self.app, window)
            App._hide_native(self.app, window)
        native.Show.assert_called_once()
        native.Hide.assert_called_once()

    def test_show_resets_help_and_only_float_windows_stay_topmost(self):
        platform = SimpleNamespace(foreground=Mock())
        with patch.dict(sys.modules, {'intext.platform_win': platform}):
            for kind in ('_settings_window', '_popup', '_shot_window', '_tray_menu'):
                with self.subTest(window=kind):
                    events = []
                    native = Mock(TopMost=True)
                    native.Handle.ToInt64.return_value = 123
                    native.Show.side_effect = lambda: events.append(('show', native.TopMost))
                    window = SimpleNamespace(native=native)
                    setattr(self.app, kind, window)
                    with patch.object(self.app, '_reset_tooltip', side_effect=lambda _: events.append('reset')):
                        with patch.object(self.app, '_arm_popup_blur'):
                            App._show_native(self.app, window)
                    self.assertEqual(events, ['reset', ('show', kind != '_settings_window')])
                    native.Activate.assert_called_once()

    def test_clearing_endpoint_does_not_keep_using_the_previous_service(self):
        self.app.settings.endpoint = "https://previous.example.test/v1/chat/completions"
        with patch.dict(sys.modules, {"intext.shell_win": SimpleNamespace(current_shell=lambda: None)}):
            self.app.save_settings({"model": "m", "endpoint": ""})
        self.assertEqual(self.app.settings.endpoint, "")
        self.assertEqual(load_settings().endpoint, "")

    def test_selection_finishing_after_open_input_cannot_retire_the_new_view(self):
        def old_selection():
            self.app.open_input()
            return "old selection"

        with patch("intext.app.threading.Thread") as worker:
            self.assertFalse(self.app._capture(old_selection))
        worker.assert_not_called()
        self.assertEqual(self.app._gen, 1)
        self.assertEqual(self.app._popup_state["mode"], "input")
        self.assertEqual(self.app._last_text, "")

    def test_cache_lookup_finishing_after_open_input_cannot_replace_the_new_view(self):
        def old_cache(_text):
            self.app.open_input()
            return Translation("old result", True, "m")

        with patch.object(self.app, "_cached", side_effect=old_cache), patch("intext.app.threading.Thread") as worker:
            self.assertFalse(self.app._capture(lambda: "old selection"))
        worker.assert_not_called()
        self.assertEqual(self.app._popup_state["mode"], "input")
        self.assertEqual(self.app._last_text, "")

    def test_shot_clipboard_failure_does_not_update_the_text_popup(self):
        import sys

        platform = SimpleNamespace(set_clipboard_text=lambda _: False)
        with patch.dict(sys.modules, {"intext.platform_win": platform}), patch.object(self.app, "_push") as push:
            self.assertFalse(self.app.copy_text("译文", report_failure=False))
            push.assert_not_called()
            self.assertFalse(self.app.copy_text("译文"))
            self.assertEqual(push.call_args.args[0]["status"], "复制失败")

    def test_copy_preserves_whitespace_only_selection(self):
        write = Mock(return_value=True)
        with patch.dict(sys.modules, {'intext.platform_win': SimpleNamespace(set_clipboard_text=write)}):
            self.assertTrue(self.app.copy_text(' \n\t', report_failure=False))
        write.assert_called_once_with(' \n\t')

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {"APPDATA": folder.name})
        env.start()
        self.addCleanup(env.stop)
        self.app = App(Settings(model="m", source="en", target="zh"))
        self.addCleanup(self.app.cache.disk.close)
        self.addCleanup(self.app._http.close)
        self.calls = []
        native = SimpleNamespace(Visible=True)
        self.app._popup = SimpleNamespace(native=native)
        self.app._on_ui = lambda window, callback: callback()
        self.app._webview_control = lambda window: SimpleNamespace(
            ExecuteScriptAsync=lambda script: self.calls.append("script")
        )
        self.app._show_native = lambda window: self.calls.append("show")
        self.app._hide_native = lambda window: self.calls.append("hide")
        self.app._sync_taskbar = lambda *_: None
        self.app._place = lambda *_: self.calls.append("move")

    def test_multimodal_popup_retains_the_image_and_translates_without_local_ocr(self):
        from intext.screenshot import Screenshot, Selection

        shot = Screenshot(b"png", Selection((10, 20, 100, 80), ()))
        settings = Settings(model="vision", shot_input="image")
        self.app._last_shot = shot
        self.app._popup_requested = True
        provider = SimpleNamespace(model="vision", source="auto", target="zh", endpoint="test", optional_fields={}, complete=lambda _: "# 译文")
        with patch("intext.app.OpenAICompatibleProvider", return_value=provider), patch("intext.ocr.recognize") as ocr:
            self.app._finish_shot(shot, 0, settings)
        ocr.assert_not_called()
        self.assertEqual(self.app._popup_state["result"], "# 译文")
        self.assertEqual(self.app._popup_state["image"], shot.data_url)

    def test_screenshot_retry_retains_capture_modes_and_uses_current_model(self):
        from intext.screenshot import Screenshot, Selection

        self.app._last_shot = Screenshot(b"png", Selection((0, 0, 100, 80), ()))
        self.app._shot_context = Settings(model="old", shot_input="image", shot_display="overlay")
        self.app.settings.model = "new"
        with patch.object(self.app, "_start_shot") as start:
            self.app.retry()
        settings = start.call_args.args[1]
        self.assertEqual((settings.model, settings.shot_input, settings.shot_display), ("new", "image", "overlay"))
        self.assertFalse(start.call_args.kwargs["use_cache"])

    def test_ocr_popup_populates_the_selection_cache_fast_path(self):
        from intext.providers import OpenAICompatibleProvider
        from intext.screenshot import OcrPage, Screenshot, Selection, TextRegion
        from intext.shot_translate import translate_shot

        http = Mock()
        http.post_json.return_value = {"choices": [{"message": {"content": "共用译文"}}]}
        settings = self.app.settings
        provider = OpenAICompatibleProvider(endpoint=settings.endpoint, api_key="", model=settings.model,
            source=settings.source, target=settings.target, http=http)
        page = OcrPage((TextRegion(0, "hello", ((0, 0), (90, 0), (90, 20), (0, 20))),))
        translate_shot(Screenshot(b"png", Selection((0, 0, 100, 30), ())), provider=provider,
                       cache=self.app.cache, input_mode="ocr", display="popup", page=page)
        self.assertEqual(self.app._cached("hello"), Translation("共用译文", True, settings.model))

    def test_stale_screenshot_does_not_start_recognition_or_a_model_request(self):
        with patch("intext.ocr.recognize") as ocr, patch("intext.app.OpenAICompatibleProvider") as provider:
            self.app._gen = 2
            self.app._finish_shot(None, 1, Settings())
        ocr.assert_not_called()
        provider.assert_not_called()

    def test_closed_overlay_is_not_reopened_when_a_result_arrives(self):
        self.app._shot_ready = True
        self.app._shot_window = SimpleNamespace(native=SimpleNamespace(Visible=False))
        self.app.hide_shot()
        self.calls.clear()
        self.app._push_shot({"seq": 0, "text": "finished", "busy": False})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.app._shot_state["text"], "finished")

    def test_cancelled_screenshot_keeps_the_previous_generation_and_capture(self):
        import sys

        previous = object()
        self.app._last_shot = previous
        platform = SimpleNamespace(hide_owned_window=lambda _: False)
        capture_mock = Mock(return_value=None)
        capture = SimpleNamespace(capture_shot=capture_mock)
        with patch.dict(sys.modules, {"intext.platform_win": platform, "intext.capture_win": capture}):
            self.app.on_shot()
        self.assertEqual(self.app._gen, 0)
        self.assertIs(self.app._last_shot, previous)
        self.assertFalse(self.app._selecting.locked())
        capture_mock.assert_called_once_with(wait_for_dwm=False)

    def test_on_shot_waits_for_dwm_only_when_hiding_or_recently_hid_a_window(self):
        import sys
        import time

        self.app._popup_hwnd = 101
        self.app._shot_hwnd = 202
        capture_mock = Mock(return_value=None)
        capture = SimpleNamespace(capture_shot=capture_mock)

        # Case 1: popup was visible -> wait_for_dwm=True
        platform = SimpleNamespace(hide_owned_window=lambda hwnd: hwnd == 101)
        with patch.dict(sys.modules, {"intext.platform_win": platform, "intext.capture_win": capture}):
            self.app.on_shot()
        capture_mock.assert_called_with(wait_for_dwm=True)

        # Case 2: shot overlay was visible -> wait_for_dwm=True
        capture_mock.reset_mock()
        self.app._last_hidden_at = 0.0
        platform = SimpleNamespace(hide_owned_window=lambda hwnd: hwnd == 202)
        with patch.dict(sys.modules, {"intext.platform_win": platform, "intext.capture_win": capture}):
            self.app.on_shot()
        capture_mock.assert_called_with(wait_for_dwm=True)

        # Case 3: neither currently visible, but a window was hidden < 100ms ago -> wait_for_dwm=True
        capture_mock.reset_mock()
        self.app._last_hidden_at = time.monotonic()
        platform = SimpleNamespace(hide_owned_window=lambda _hwnd: False)
        with patch.dict(sys.modules, {"intext.platform_win": platform, "intext.capture_win": capture}):
            self.app.on_shot()
        capture_mock.assert_called_with(wait_for_dwm=True)

        # Case 4: nothing visible and nothing recently hidden -> wait_for_dwm=False
        capture_mock.reset_mock()
        self.app._last_hidden_at = 0.0
        self.app._shot_window = SimpleNamespace(native=SimpleNamespace(Visible=False))
        with patch.dict(sys.modules, {"intext.platform_win": platform, "intext.capture_win": capture}):
            self.app.on_shot()
        capture_mock.assert_called_with(wait_for_dwm=False)

        # Case 5: rapid follow-up screenshot right after previous capture overlay closed -> wait_for_dwm=True
        capture_mock.reset_mock()
        with patch.dict(sys.modules, {"intext.platform_win": platform, "intext.capture_win": capture}):
            self.app.on_shot()
        capture_mock.assert_called_with(wait_for_dwm=True)

    def test_result_update_does_not_move_or_activate_popup(self):
        self.app._push(self.app._pending_state("hello"), enter=True)
        self.calls.clear()
        self.app._push(self.app._result_state("hello", "你好"), enter=False, reveal=False)
        self.assertEqual(self.calls, ["script"])

    def test_startup_toggle_failure_preserves_menu_and_reports_actual_state(self):
        with patch('intext.startup.is_enabled', return_value=False), patch('intext.startup.set_enabled', side_effect=OSError('failed')), patch.object(self.app, 'hide_tray_menu') as hide:
            result = self.app.tray_action('startup')
        self.assertFalse(result['startup'])
        self.assertTrue(result['error'])
        hide.assert_not_called()

    def test_startup_toggle_success_closes_menu_after_confirmed_write(self):
        with patch('intext.startup.is_enabled', return_value=False), patch('intext.startup.set_enabled', return_value=True) as enable, patch.object(self.app, 'hide_tray_menu') as hide:
            result = self.app.tray_action('startup')
        enable.assert_called_once_with(True)
        hide.assert_called_once()
        self.assertTrue(result['startup'])

    def test_saved_pin_does_not_reopen_popup_during_startup(self):
        self.app._pinned = True
        native = self.app._popup.native
        native.Hide = Mock()
        with patch.object(self.app, '_prepare_tool_window'):
            self.app._prepare_popup()
            native.Hide.assert_called_once()
            native.Hide.reset_mock()
            self.app._popup_requested = True
            self.app._prepare_popup()
            native.Hide.assert_not_called()

    def test_tray_quit_allows_api_reply_before_disposing_windows(self):
        with patch.object(self.app, 'request_quit') as request, patch.object(self.app, 'quit') as quit_now:
            self.app.tray_action('quit')
        request.assert_called_once()
        quit_now.assert_not_called()

    def test_result_does_not_reopen_a_dismissed_popup(self):
        self.app._push(self.app._pending_state("hello"), enter=True)
        self.app.hide()
        self.calls.clear()
        self.app._push(self.app._result_state("hello", "你好"), enter=False, reveal=False)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.app._popup_state["result"], "你好")

    def test_pinned_capture_preserves_position_and_explicit_hide_works(self):
        self.app._pinned = True
        self.app._push(self.app._pending_state("hello"), enter=False)
        self.assertEqual(self.calls, ["script"])
        self.app.hide()
        self.assertEqual(self.calls, ["script", "hide"])
        self.assertTrue(self.app._pinned)

    def test_queued_older_result_cannot_replace_newer_selection(self):
        queue = []
        self.app._on_ui = lambda window, callback: queue.append(callback)
        self.app._push(self.app._pending_state("old"), enter=True)
        self.app._gen += 1
        self.app._push(self.app._pending_state("new"), enter=True)
        queue[0]()
        self.assertEqual(self.calls, [])
        queue[1]()
        self.assertEqual(self.calls, ["move", "show", "script"])
        self.app._push({"seq": 0, "source": "old"}, enter=False)
        self.assertEqual(self.app._popup_state["source"], "new")

    def test_queued_show_is_cancelled_by_hide(self):
        queue = []
        self.app._on_ui = lambda window, callback: queue.append(callback)
        self.app._push(self.app._pending_state("hello"), enter=True)
        self.app.hide()
        queue[0]()
        self.assertEqual(self.calls, [])

    def test_finishing_request_keeps_its_original_language_and_model(self):
        def finish(text, **kwargs):
            self.app.settings.model = "new-model"
            self.app.settings.source = "ja"
            self.app.settings.target = "en"
            return Translation("你好", False, "m")

        self.app.translator = lambda **_: SimpleNamespace(
            source="en", target="zh", model="m", translate=finish
        )
        self.app._finish("hello", 0)
        self.assertEqual(self.app._popup_state["model"], "m")
        self.assertEqual(self.app._popup_state["resultLang"], "zh")
        self.assertEqual(self.app._popup_state["from"], "英语")

    def test_superseded_worker_does_not_start_a_request(self):
        self.app._gen = 2
        with patch.object(self.app, "translator") as translator:
            self.app._finish("old", 1)
        translator.assert_not_called()

    def test_swapping_translates_the_previous_result(self):
        self.app._last_text = "hello"
        self.app._popup_state = self.app._result_state("hello", "你好")
        with patch("intext.app.threading.Thread") as thread:
            self.app.swap()
        self.assertEqual(thread.call_args.kwargs["args"][0], "你好")
        self.assertEqual((self.app.settings.source, self.app.settings.target), ("zh", "en"))

    def test_failed_capture_cannot_retry_a_previous_selection(self):
        self.app._last_text = "previous selection"
        self.app._capture(lambda: "")
        self.assertEqual(self.app._last_text, "")
        with patch("intext.app.threading.Thread") as thread:
            self.app.retry()
        thread.assert_not_called()

    def test_empty_selection_opens_input_without_reusing_a_previous_source(self):
        for empty in (None, "", "  \n "):
            with self.subTest(empty=empty):
                self.app._last_text = "previous selection"
                self.assertTrue(self.app._capture(lambda: empty))
                self.assertEqual(self.app._last_text, "")
                self.assertEqual(self.app._popup_state["mode"], "input")
                self.assertEqual(self.app._popup_state["status"], "输入翻译")
                self.assertEqual(self.app._popup_state["source"], "")

    def test_selection_focus_change_does_not_open_the_input_over_another_app(self):
        platform = SimpleNamespace(focused_hwnd=Mock(side_effect=[100, 200]), read_selected_text=Mock(return_value=None))
        with patch.dict(sys.modules, {"intext.platform_win": platform}):
            self.assertFalse(self.app._capture(self.app._read_selection))
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.app._popup_state)

    def test_cancelled_selection_preserves_the_pending_translation(self):
        generation = self.app._gen
        text = "current selection"
        self.app._last_text = text
        self.app._push(self.app._pending_state(text), enter=True)
        before = self.app._popup_state.copy()
        request, worker = self.app._scopes_for(generation, key=self.app._text_request_key(text))

        with patch.object(self.app, "_read_selection", side_effect=CancelledError):
            self.app.on_hotkey()

        self.assertEqual(self.app._gen, generation)
        self.assertEqual(self.app._popup_state, before)
        request.check()
        worker.check()
        self.app._push(self.app._result_state(text, "译文"), enter=False, reveal=False)
        self.assertEqual(self.app._popup_state["result"], "译文")

    def test_unconfigured_hotkey_only_opens_the_translation_popup(self):
        self.app.settings.model = ""
        self.app._read_selection = lambda: "selected text"
        with patch.object(self.app, "open_settings") as settings:
            self.app.on_hotkey()
        settings.assert_not_called()
        self.assertEqual(self.app._popup_state["source"], "selected text")
        self.assertEqual(self.app._popup_state["status"], "未配置")
        self.assertEqual(self.calls, ["move", "show", "script"])

    def test_auto_language_swap_waits_for_a_language_and_uses_the_selected_one(self):
        self.app.settings.source = "auto"
        self.app._popup_state = self.app._result_state("こんにちは", "你好")
        with patch("intext.app.threading.Thread") as thread:
            self.app.swap()
            thread.assert_not_called()
            self.app.swap("ja")
        self.assertEqual((self.app.settings.source, self.app.settings.target), ("zh", "ja"))
        self.assertEqual(thread.call_args.kwargs["args"][0], "你好")

    def test_input_submission_uses_the_same_translation_path(self):
        self.app.open_input()
        self.assertEqual(self.app._popup_state["mode"], "input")
        self.assertTrue(self.app._popup_requested)
        self.assertEqual(self.app._last_text, "")
        with patch.object(self.app, "_capture") as capture:
            self.app.submit_text("  First paragraph.\n\nSecond paragraph.  ")
        self.assertEqual(capture.call_args.args[0](), "First paragraph.\n\nSecond paragraph.")

    def test_input_submission_reports_when_capture_cannot_start(self):
        with patch.object(self.app, "_capture", return_value=False):
            self.assertFalse(self.app.submit_text("text"))
        self.assertFalse(self.app.submit_text("   "))

    def test_changing_input_language_preserves_the_draft(self):
        self.app.open_input()
        self.app.set_languages({"source": "auto", "target": "ja"})
        self.assertEqual(self.app._popup_state["mode"], "input")
        self.assertNotIn("draft", self.app._popup_state)
        self.assertEqual(self.app._popup_state["resultLang"], "ja")

    def test_changing_languages_during_source_edit_keeps_the_result_without_retranslating(self):
        self.app._last_text = "hello"
        self.app._popup_state = self.app._result_state("hello", "你好")
        with patch("intext.app.threading.Thread") as worker:
            self.app.set_languages({"source": "en", "target": "ja", "editing": True, "editSeq": self.app._gen})
        worker.assert_not_called()
        self.assertEqual(self.app._popup_state["mode"], "edit")
        self.assertEqual(self.app._popup_state["source"], "hello")
        self.assertEqual(self.app._popup_state["result"], "你好")
        self.assertEqual(self.app._popup_state["resultLang"], "ja")
        self.assertEqual(self.app._popup_state["status"], "输入翻译")

    def test_changing_languages_while_editing_ocr_text_keeps_the_screenshot_context(self):
        self.app._last_shot = object()
        self.app._popup_state = self.app._result_state("recognized text", "译文")
        self.app._popup_state["shot"] = True
        with patch("intext.app.threading.Thread") as worker:
            self.app.set_languages({"source": "en", "target": "ja", "editing": True, "editSeq": self.app._gen})
        worker.assert_not_called()
        self.assertTrue(self.app._popup_state["shot"])
        self.assertEqual(self.app._popup_state["source"], "recognized text")
        self.assertEqual(self.app._popup_state["result"], "译文")

    def test_stale_editor_actions_cannot_replace_a_newer_selection(self):
        self.app._last_text = "new selection"
        self.app._next_generation()
        self.app._popup_state = self.app._result_state("new selection", "新译文")
        generation = self.app._gen
        with patch("intext.app.threading.Thread") as worker, patch("intext.app.save_settings") as save:
            self.assertFalse(self.app.submit_text("old draft", expected_generation=generation - 1))
            self.assertFalse(self.app.retry(use_cache=True, expected_generation=generation - 1))
            self.assertFalse(self.app.set_languages({"source": "en", "target": "ja", "editing": True, "editSeq": generation - 1}))
        worker.assert_not_called()
        save.assert_not_called()
        self.assertEqual(self.app._gen, generation)
        self.assertEqual(self.app.settings.target, "zh")
        self.assertEqual(self.app._popup_state["source"], "new selection")
        self.assertTrue(self.app._selecting.acquire(blocking=False))
        self.app._selecting.release()

    def test_changing_result_language_retranslates_the_original_text(self):
        self.app._last_text = "hello"
        with patch("intext.app.threading.Thread") as thread:
            self.app.set_languages({"source": "en", "target": "ja"})
        self.assertEqual(thread.call_args.kwargs["args"][0], "hello")
        self.assertEqual(self.app._popup_state["resultLang"], "ja")
        self.assertEqual(self.app.settings.target, "ja")

    def test_user_shortcuts_survive_restart(self):
        path = Path(os.environ["APPDATA"]) / "settings.json"
        for key in ("ctrl+alt+t", "ctrl+alt+m", "ctrl+alt+n"):
            save_settings(Settings(hotkey=key, shot_hotkey="ctrl+alt+x"), path)
            loaded = load_settings(path)
            self.assertEqual(loaded.hotkey, key)
            self.assertEqual(loaded.shot_hotkey, "ctrl+alt+x")

    def test_save_trims_pasted_connection_values_and_returns_hotkey_feedback(self):
        with patch.dict(sys.modules, {"intext.shell_win": SimpleNamespace(current_shell=lambda: None)}):
            feedback = self.app.save_settings({
                "model": " m ", "endpoint": " https://example.test/completions ", "apiKey": " secret ",
                "hotkey": "invalid", "shotHotkey": "ctrl+alt+x",
            })
        self.assertEqual(feedback["hotkeyError"], "无效")
        self.assertEqual(self.app.settings.shot_hotkey, "ctrl+alt+e")
        self.assertEqual(self.app.settings.model, "m")
        self.assertEqual(self.app.settings.endpoint, "https://example.test/completions")
        self.assertEqual(self.app.settings.api_key, "secret")

    def test_settings_write_failure_preserves_effective_settings_and_shortcuts(self):
        old = self.app.settings.to_dict()
        save_settings(self.app.settings)
        endpoint = "https://new.example.test/completions"

        def register(select, shot):
            self.assertEqual(load_settings().hotkey, select)
            self.assertEqual(load_settings().shot_hotkey, shot)
            self.assertEqual(self.app.settings.endpoint, endpoint)
            return {"hotkeyError": "已被占用"}

        shell = SimpleNamespace(update_hotkeys=Mock(side_effect=register), errors=lambda: {})
        payload = {"endpoint": endpoint, "model": "new-model", "hotkey": "ctrl+alt+t"}
        with patch.dict(sys.modules, {"intext.shell_win": SimpleNamespace(current_shell=lambda: shell)}):
            with patch("intext.config.os.replace", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    self.app.save_settings(payload)
            self.assertEqual(self.app.settings.to_dict(), old)
            self.assertEqual(load_settings().to_dict(), old)
            shell.update_hotkeys.assert_not_called()
            feedback = self.app.save_settings(payload)

        shell.update_hotkeys.assert_called_once_with("ctrl+alt+t", "ctrl+alt+e")
        self.assertEqual(feedback["hotkeyError"], "已被占用")
        self.assertEqual(load_settings().endpoint, endpoint)

    def test_failed_language_write_does_not_retire_the_current_translation(self):
        generation = self.app._gen
        self.app._push(self.app._pending_state("hello"), enter=True)
        request, worker = self.app._scopes_for(generation)
        with patch("intext.app.save_settings", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.app.set_languages({"source": "en", "target": "ja", "editing": True, "editSeq": generation})
        self.assertEqual(self.app.settings.target, "zh")
        self.assertEqual(self.app._gen, generation)
        request.check()
        worker.check()

    def test_theme_refresh_updates_icons_and_settings_frame(self):
        with patch.object(self.app, "refresh_icons") as icons, patch.object(self.app, "_shape_settings") as shape:
            self.app.refresh_theme()
        icons.assert_called_once_with()
        shape.assert_called_once_with()

    def test_quit_closes_tiered_cache(self):
        self.app._popup.destroy = Mock()
        with patch.object(self.app.cache, "close") as close_cache:
            self.app.quit()
        close_cache.assert_called_once_with()
        self.app._popup.destroy.assert_called_once_with()

    def test_cancelled_screenshot_preserves_pinned_popup_position(self):
        self.app._pinned = True
        self.app._popup_placed = True
        self.app._popup_hwnd = 101
        self.app._popup_state = self.app._result_state("hello", "你好")
        self.calls.clear()
        platform = SimpleNamespace(hide_owned_window=lambda hwnd: hwnd == 101)
        capture_mock = Mock(return_value=None)
        capture = SimpleNamespace(capture_shot=capture_mock)
        with patch.dict(sys.modules, {"intext.platform_win": platform, "intext.capture_win": capture}):
            self.app.on_shot()
        self.assertNotIn("move", self.calls)
        self.assertIn("script", self.calls)
        capture_mock.assert_called_once_with(wait_for_dwm=True)

    def test_set_languages_editing_returns_new_generation(self):
        self.app._last_text = "hello"
        self.app._popup_state = self.app._result_state("hello", "你好")
        old_gen = self.app._gen
        returned = self.app.set_languages({"source": "en", "target": "ja", "editing": True, "editSeq": old_gen})
        self.assertIs(type(returned), int)
        self.assertEqual(returned, self.app._gen)
        self.assertGreater(returned, old_gen)
        self.assertEqual(self.app._popup_state["seq"], returned)

    def test_set_languages_and_swap_use_cached_result_without_spawning_thread(self):
        self.app._last_text = "hello"
        self.app.cache.put(self.app._text_request_key("hello")[0], "你好")
        self.app.settings.target = "ja"
        self.app.cache.put(self.app._text_request_key("hello")[0], "こんにちは")
        self.app.settings.target = "zh"
        with patch("intext.app.threading.Thread") as worker:
            self.app.set_languages({"source": "en", "target": "ja"})
        worker.assert_not_called()
        self.assertEqual(self.app._popup_state["result"], "こんにちは")

        self.app.settings.source, self.app.settings.target = "en", "zh"
        self.app._popup_state = self.app._result_state("hello", "你好")
        self.app.settings.source, self.app.settings.target = "zh", "en"
        self.app.cache.put(self.app._text_request_key("你好")[0], "hello")
        self.app.settings.source, self.app.settings.target = "en", "zh"
        with patch("intext.app.threading.Thread") as worker:
            self.app.swap()
        worker.assert_not_called()
        self.assertEqual(self.app._popup_state["result"], "hello")

    def test_finish_shot_reuses_ocr_page_within_same_model_family(self):
        from intext.screenshot import OcrPage, Screenshot, Selection, TextRegion

        shot = Screenshot(b"png", Selection((0, 0, 100, 40), ()))
        page = OcrPage((TextRegion(0, "Hello", ((0, 0), (80, 0), (80, 20), (0, 20))),))
        self.app._shot_page = ("ch", page)
        settings = Settings(model="m", source="en", target="zh", shot_input="ocr", shot_display="popup")
        provider = SimpleNamespace(model="m", source="en", target="zh", endpoint="test", optional_fields={}, complete=lambda _: "你好")
        with patch("intext.ocr.recognize") as recognize, patch("intext.app.OpenAICompatibleProvider", return_value=provider):
            self.app._finish_shot(shot, 0, settings)
        recognize.assert_not_called()
        self.assertEqual(self.app._popup_state["result"], "你好")

    def test_hide_shot_release_clears_image_state(self):
        self.app._last_shot = object()
        self.app._shot_page = ("ch", object())
        self.app._shot_state = {"seq": 0, "image": "data:image/png;base64,abc"}
        self.app._shot_placed = True
        self.app._shot_window = SimpleNamespace(native=SimpleNamespace(Visible=True))
        self.app.hide_shot(release=True)
        self.assertIsNone(self.app._last_shot)
        self.assertIsNone(self.app._shot_page)
        self.assertIsNone(self.app._shot_state)
        self.assertFalse(self.app._shot_placed)

    def test_refresh_icons_skips_unchanged_path(self):
        path = str(self.app.icon_path())
        self.app._icon_path_applied = path
        with patch.object(self.app, "_on_ui") as on_ui:
            self.app.refresh_icons()
        on_ui.assert_not_called()


if __name__ == "__main__":
    unittest.main()
