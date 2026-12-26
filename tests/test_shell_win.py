import sys
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(sys.platform == 'win32', 'requires Windows tray APIs')
class ShellTests(unittest.TestCase):
    def setUp(self):
        from intext import shell_win

        self.module = shell_win
        self.shell = shell_win.Shell(
            hotkey='ctrl+alt+q', tip='Intext', icon_path=lambda: 'fixture.ico',
            on_hotkey=Mock(), on_open=Mock(), on_quit=Mock(),
        )

    def test_taskbar_recreation_adds_the_icon_again(self):
        self.assertGreater(self.shell._taskbar_created, 0)
        with patch.object(self.shell, '_add_icon') as add:
            result = self.shell._wndproc(0, self.shell._taskbar_created, 0, 0)
        self.assertEqual(result, 0)
        add.assert_called_once()

    def test_idle_shell_does_not_install_a_mouse_hook_and_active_watch_is_scoped(self):
        from intext import platform_win
        self.shell.on_outside_click = Mock()
        self.shell.hwnd = 123
        with patch.object(platform_win, 'install_outside_click_hook', return_value=True) as install, \
             patch.object(platform_win, 'uninstall_outside_click_hook') as uninstall, \
             patch.object(self.module.user32, 'PostMessageW'):
            self.shell._update_outside_watch()
            install.assert_not_called()
            self.shell.set_outside_click_enabled(True)
            self.shell._wndproc(123, self.module.WM_OUTSIDE_WATCH, 0, 0)
            install.assert_called_once_with(self.shell._post_outside_click)
            self.assertTrue(self.shell._outside_active)
            self.shell.set_outside_click_enabled(False)
            self.shell._wndproc(123, self.module.WM_OUTSIDE_WATCH, 0, 0)
            self.assertFalse(self.shell._outside_active)
            self.assertEqual(uninstall.call_count, 2)

    def test_hook_posts_click_instead_of_executing_application_code(self):
        callback = Mock()
        self.shell.on_outside_click = callback
        self.shell.hwnd = 123
        self.shell._outside_active = self.shell._outside_requested = True
        with patch.object(self.module.user32, 'PostMessageW') as post:
            self.shell._post_outside_click(-1920, -200)
        callback.assert_not_called()
        post.assert_called_once_with(123, self.module.WM_OUTSIDE_CLICK, (-1920) & 0xFFFFFFFF, -200)
        self.shell._wndproc(123, self.module.WM_OUTSIDE_CLICK, (-1920) & 0xFFFFFFFF, -200)
        callback.assert_called_once_with(-1920, -200)
        self.shell._outside_requested = False
        self.shell._wndproc(123, self.module.WM_OUTSIDE_CLICK, 10, 10)
        callback.assert_called_once()

    def test_failed_hotkey_registration_reports_immediately_and_retries_on_timer(self):
        self.shell.hwnd = 123
        with patch.object(self.shell, '_ensure_hotkey', side_effect=[('已被占用', 1409), ('', 0)]), \
             patch.object(self.shell, '_register_one') as retry, \
             patch.object(self.shell, '_log_registration'), \
             patch.object(self.module.user32, 'SetTimer') as timer:
            self.shell._register()
        retry.assert_not_called()
        self.assertEqual(self.shell.errors()['hotkeyError'], '已被占用')
        timer.assert_called_once_with(123, self.module.ID_HOTKEY_RETRY, 200, None)

    def test_readding_icon_releases_the_old_handle_and_keeps_notification_version(self):
        self.shell.hwnd = 123
        self.shell._icon = 10
        with patch.object(self.module, 'small_icon_size', return_value=16), \
             patch.object(self.module, 'load_tray_icon', return_value=20), \
             patch.object(self.module, 'destroy_icon') as destroy, \
             patch.object(self.module.shell32, 'Shell_NotifyIconW', return_value=True) as notify:
            self.shell._add_icon()
        self.assertEqual(self.shell._icon, 20)
        destroy.assert_called_once_with(10)
        self.assertEqual([call.args[0] for call in notify.call_args_list],
                         [self.module.NIM_ADD, self.module.NIM_SETVERSION])

    def test_readding_can_reuse_the_existing_icon_when_loading_fails(self):
        self.shell._icon = 10
        with patch.object(self.module, 'small_icon_size', return_value=16), \
             patch.object(self.module, 'load_tray_icon', return_value=None), \
             patch.object(self.module, 'destroy_icon') as destroy, \
             patch.object(self.module.shell32, 'Shell_NotifyIconW', return_value=True):
            self.shell._add_icon()
        self.assertEqual(self.shell._icon, 10)
        destroy.assert_not_called()

    def test_post_message_argtypes_are_bound(self):
        self.assertIsNotNone(self.module.user32.PostMessageW.argtypes)
        self.assertEqual(len(self.module.user32.PostMessageW.argtypes), 4)

    def test_swap_hotkeys_updates_tray_tooltip(self):
        self.shell.hwnd = 123
        self.shell.tip = 'Intext  Ctrl + Alt + Q'
        with patch.object(self.shell, '_register'), \
             patch.object(self.module.shell32, 'Shell_NotifyIconW', return_value=True) as notify:
            self.shell._swap_hotkeys('ctrl+alt+t', 'ctrl+alt+e')
        self.assertEqual(self.shell.tip, 'Intext  Ctrl + Alt + T')
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[0], self.module.NIM_MODIFY)

    def test_unrelated_setting_change_does_not_reload_theme_or_icon(self):
        import ctypes
        self.shell.on_theme = Mock()
        self.shell.on_network_change = Mock()
        buf = ctypes.create_unicode_buffer('UnrelatedSetting')
        with patch.object(self.shell, '_replace_icon') as replace:
            self.shell._wndproc(123, self.module.WM_SETTINGCHANGE, 0, ctypes.addressof(buf))
        replace.assert_not_called()
        self.shell.on_theme.assert_not_called()
        self.shell.on_network_change.assert_not_called()

        net_buf = ctypes.create_unicode_buffer('InternetSettings')
        with patch.object(self.shell, '_replace_icon') as replace:
            self.shell._wndproc(123, self.module.WM_SETTINGCHANGE, 0, ctypes.addressof(net_buf))
        replace.assert_not_called()
        self.shell.on_theme.assert_not_called()
        self.shell.on_network_change.assert_called_once()
