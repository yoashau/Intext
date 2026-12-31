import ctypes
import os
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor


@unittest.skipUnless(sys.platform == "win32", "requires the native Windows capture window")
class NativeCaptureTests(unittest.TestCase):
    def test_edge_only_rendering_matches_full_antialias_fill_without_seams(self):
        from array import array
        from itertools import chain
        from PIL import Image
        from intext.capture_win import _Surface
        from intext.selection_win import FreehandFill
        from intext.screenshot import freehand_path

        size = (240, 240)
        source = _Surface(size, Image.new("RGB", size, (250, 230, 210)).tobytes("raw", "BGRX"))
        fill = FreehandFill(source)
        try:
            for points in ([(15, 20), (200, 65), (160, 190), (25, 160)],
                           [(20, 20), (210, 40), (80, 90), (210, 210), (40, 180)],
                           [(15, 15), (220, 220), (220, 15), (15, 220)]):
                pixels = Image.new("RGB", size, (120, 110, 100)).tobytes("raw", "BGRX")
                fast, reference = _Surface(size, pixels), _Surface(size, pixels)
                path, graphics = ctypes.c_void_p(), ctypes.c_void_p()
                try:
                    fill.draw(fast.dc, points, (0, 0, *size))
                    vertices, kinds = freehand_path(points)
                    coordinates = array("f", chain.from_iterable(vertices))
                    values = (ctypes.c_float * len(coordinates)).from_buffer(coordinates)
                    types = (ctypes.c_ubyte * len(kinds)).from_buffer_copy(kinds)
                    api = fill.api
                    fill.check(api.GdipCreatePath2(values, types, len(kinds), 0, ctypes.byref(path)))
                    fill.check(api.GdipCreateFromHDC(reference.dc, ctypes.byref(graphics)))
                    fill.check(api.GdipSetSmoothingMode(graphics, 5))
                    fill.check(api.GdipSetPixelOffsetMode(graphics, 4))
                    fill.check(api.GdipSetInterpolationMode(graphics, 5))
                    fill.check(api.GdipFillPath(graphics, fill.brush, path))
                    api.GdipDeleteGraphics(graphics)
                    graphics.value = None
                    self.assertEqual(fast.to_image().tobytes(), reference.to_image().tobytes())
                finally:
                    if graphics:
                        fill.api.GdipDeleteGraphics(graphics)
                    if path:
                        fill.api.GdipDeletePath(path)
                    reference.close()
                    fast.close()
        finally:
            fill.close()
            source.close()

    def test_smooth_preview_and_export_use_matching_coverage_and_preserve_image_detail(self):
        from PIL import Image
        from intext.capture_win import _Surface
        from intext.selection_win import FreehandFill
        from intext.screenshot import lasso_selection, mask_screenshot

        size = (220, 220)
        points = [(15, 20), (200, 65), (160, 190), (25, 160)]
        source = _Surface(size, Image.new("RGB", size, "white").tobytes("raw", "BGRX"))
        frame = _Surface(size, Image.new("RGB", size, "black").tobytes("raw", "BGRX"))
        fill = FreehandFill(source)
        try:
            fill.draw(frame.dc, points, (0, 0, *size))
            selection = lasso_selection(points)
            x, y, w, h = selection.rect
            preview = frame.to_image().crop((x, y, x+w, y+h))
            output = mask_screenshot(Image.new("RGB", size, "black"), selection).image()
            error = max(abs(a[0]+b[0]-255) for a, b in zip(preview.getdata(), output.getdata()))
            self.assertLessEqual(error, 4, "preview and export must cover the same subpixels")
        finally:
            fill.close()
            frame.close()
            source.close()
        image = Image.new("RGB", size)
        for y in range(size[1]):
            for x in range(size[0]):
                image.putpixel((x, y), (x, y, 255 if (x+y) % 2 else 0))
        selection = lasso_selection([(10, 10), (210, 10), (210, 210), (10, 210)])
        output = mask_screenshot(image, selection).image()
        self.assertEqual(output.crop((10, 10, 190, 190)).tobytes(), image.crop((20, 20, 200, 200)).tobytes())

    def test_lasso_preview_reveals_black_with_a_soft_fill(self):
        from PIL import Image
        from intext.capture_win import _Surface, _selection_preview
        from intext.selection_win import FreehandFill
        from intext.screenshot import lasso_selection, mask_screenshot

        size = (120, 120)
        points = [(20, 20), (100, 20), (90, 100), (20, 100)]
        black = Image.new("RGB", size, "black")
        preview = _selection_preview(black)
        source = _Surface(size, preview.tobytes("raw", "BGRX"))
        frame = _Surface(size, black.tobytes("raw", "BGRX"))
        fill = FreehandFill(source)
        try:
            fill.draw(frame.dc, points, (0, 0, *size))
            rendered = frame.to_image()
            self.assertEqual(rendered.getpixel((60, 60)), (28, 28, 28))
            self.assertEqual(rendered.getpixel((10, 10)), (0, 0, 0))
            # Antialiasing may lighten edge pixels up to the fill, with no brighter rim.
            self.assertEqual(rendered.getextrema(), ((0, 28),) * 3)
            crop = mask_screenshot(black, lasso_selection(points)).image()
            self.assertEqual(crop.getpixel((40, 40)), (0, 0, 0))
        finally:
            fill.close()
            frame.close()
            source.close()

    def test_native_frozen_surface_is_cropped_in_physical_screen_coordinates(self):
        from unittest.mock import patch
        from PIL import Image
        from intext import capture_win
        from intext.screenshot import rectangle_selection

        rect = (-120, -40, 80, 60)
        image = Image.new("RGB", rect[2:], (30, 40, 50))
        for y in range(20, 41):
            for x in range(10, 41):
                image.putpixel((x, y), (x, y, 200))
        frozen = capture_win._Surface(image.size, image.tobytes("raw", "BGRX"))
        selection = rectangle_selection((10, 20), (40, 40), rect[:2])
        with patch.object(capture_win, "virtual_screen", return_value=rect), \
             patch.object(capture_win, "_screen_surface", return_value=frozen), \
             patch.object(capture_win, "select_region", return_value=selection):
            shot = capture_win.capture_shot()
        self.assertEqual(shot.selection.rect, (-110, -20, 31, 21))
        self.assertEqual(shot.image().getpixel((0, 0)), (10, 20, 200))
        self.assertEqual(shot.image().getpixel((30, 20)), (40, 40, 200))
        self.assertIsNone(frozen.dc)

    def test_hint_edges_composite_without_dark_halos_at_common_dpi_scales(self):
        from ctypes import wintypes
        from PIL import Image
        from intext.capture_win import _hint_image, _Surface

        blend = ctypes.WinDLL("msimg32", use_last_error=True).AlphaBlend
        blend.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                          wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        blend.restype = wintypes.BOOL
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        gdi.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi.GetPixel.restype = wintypes.COLORREF
        for scale, light in ((1.0, True), (1.25, False), (1.5, True), (2.0, False)):
            with self.subTest(scale=scale, light=light):
                hint, premultiplied = _hint_image(scale, light)
                alpha = hint.getchannel("A")
                self.assertTrue(any(0 < value < 255 for value in alpha.getdata()), "hint edges must be antialiased")
                background = Image.new("RGB", hint.size, (171, 195, 219))
                expected = Image.alpha_composite(background.convert("RGBA"), hint).convert("RGB")
                destination = _Surface(hint.size, background.tobytes("raw", "BGRX"))
                source = _Surface(hint.size, premultiplied)
                try:
                    self.assertTrue(blend(destination.dc, 0, 0, *hint.size, source.dc, 0, 0, *hint.size, 0x01FF0000))
                    for y in range(0, hint.height, 3):
                        for x in range(0, hint.width, 3):
                            color = gdi.GetPixel(destination.dc, x, y)
                            actual = (color & 255, color >> 8 & 255, color >> 16 & 255)
                            self.assertTrue(all(abs(a - b) <= 2 for a, b in zip(actual, expected.getpixel((x, y)))),
                                            f"incorrect alpha blend at {x}, {y}: {actual}")
                finally:
                    source.close()
                    destination.close()

    def test_rectangles_freehand_and_cancel_reuse_the_worker_without_leaking_windows(self):
        from ctypes import wintypes
        from PIL import Image
        from intext.capture_win import select_region

        user = ctypes.WinDLL("user32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

        def find():
            found = []
            def visit(hwnd, _):
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                name = ctypes.create_unicode_buffer(128)
                user.GetClassNameW(hwnd, name, len(name))
                if pid.value == os.getpid() and name.value.startswith("IntextCapture"):
                    found.append(hwnd)
                return True
            user.EnumWindows(callback_type(visit), 0)
            return found[0] if found else None

        cases = (
            ([(40, 40), (240, 140)], None, (90, 90, 201, 101)),
            ([(240, 140), (40, 40)], None, (90, 90, 201, 101)),
            ([(40, 40), (240, 40), (220, 140), (40, 140)], 0, (90, 90, 201, 101)),
            ([(40, 40), (240, 40), (220, 140), (40, 140)], 2, (90, 90, 201, 101)),
            (None, None, None),
            ([(40, 40), (240, 140)], None, (90, 90, 201, 101)),
        )
        with ThreadPoolExecutor(max_workers=1) as worker:
            for points, control_at, expected in cases:
                future = worker.submit(select_region, Image.new("RGB", (500, 300), "white"), (50, 50, 500, 300))
                deadline = time.monotonic() + 5
                hwnd = None
                while not hwnd and time.monotonic() < deadline:
                    hwnd = find()
                    time.sleep(0.01)
                self.assertIsNotNone(hwnd)
                try:
                    if points is None:
                        user.PostMessageW(hwnd, 0x0100, 0x1B, 0)
                        self.assertIsNone(future.result(timeout=5))
                    else:
                        for index, (x, y) in enumerate(points):
                            control = control_at is not None and index >= control_at
                            user.PostMessageW(hwnd, 0x0201 if index == 0 else 0x0200, 1 | (8 if control else 0), x | y << 16)
                        x, y = points[-1]
                        # Releasing Ctrl before the mouse does not change a freehand stroke into a rectangle.
                        user.PostMessageW(hwnd, 0x0202, 0, x | y << 16)
                        selection = future.result(timeout=5)
                        self.assertEqual(selection.rect, expected)
                        self.assertEqual(len(selection.points), 4)
                        if control_at is not None:
                            self.assertEqual(selection.points[2], (180, 100))
                finally:
                    if find():
                        user.PostMessageW(hwnd, 0x0100, 0x1B, 0)
                self.assertIsNone(find())

    def test_drag_frames_do_not_expose_the_dimmed_intermediate_pass(self):
        from ctypes import wintypes
        from PIL import Image, ImageDraw
        from intext.capture_win import select_region

        user = ctypes.WinDLL("user32", use_last_error=True)
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user.GetDC.argtypes = [wintypes.HWND]
        user.GetDC.restype = wintypes.HDC
        user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        gdi.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi.GetPixel.restype = wintypes.COLORREF

        def find():
            found = []
            def visit(hwnd, _):
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                name = ctypes.create_unicode_buffer(128)
                user.GetClassNameW(hwnd, name, len(name))
                if pid.value == os.getpid() and name.value.startswith("IntextCapture"):
                    found.append(hwnd)
                return True
            user.EnumWindows(callback_type(visit), 0)
            return found[0] if found else None

        image = Image.new("RGB", (500, 300), (250, 230, 210))
        ImageDraw.Draw(image).rectangle((0, 0, 49, 299), fill="black")
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(select_region, image, (50, 50, 500, 300))
            deadline, hwnd = time.monotonic() + 5, None
            while not hwnd and time.monotonic() < deadline:
                hwnd = find()
                time.sleep(0.01)
            self.assertTrue(hwnd)
            try:
                user.PostMessageW(hwnd, 0x0201, 1, 20 | 20 << 16)
                user.PostMessageW(hwnd, 0x0200, 1, 130 | 130 << 16)
                dc = user.GetDC(hwnd)
                self.assertTrue(dc)
                try:
                    expected = 250 | 230 << 8 | 210 << 16
                    deadline = time.monotonic() + 2
                    while gdi.GetPixel(dc, 60, 60) != expected and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(gdi.GetPixel(dc, 60, 60), expected)
                    red, green, blue = (round(channel * 122 / 255) for channel in (250, 230, 210))
                    dimmed = red | green << 8 | blue << 16
                    self.assertNotEqual(dimmed, expected)
                    for x, y in ((80, 20), (80, 129), (129, 80)):
                        self.assertEqual(gdi.GetPixel(dc, x, y), expected)
                    for x, y in ((80, 19), (80, 130), (19, 80), (130, 80)):
                        self.assertEqual(gdi.GetPixel(dc, x, y), 0 if x < 50 else dimmed)
                    shadow_fill = 28 | 28 << 8 | 28 << 16
                    for x, y in ((30, 80), (30, 20), (30, 129), (20, 80)):
                        self.assertEqual(gdi.GetPixel(dc, x, y), shadow_fill)
                    self.assertEqual(gdi.GetPixel(dc, 30, 19), 0)
                    self.assertEqual(gdi.GetPixel(dc, 30, 130), 0)
                    samples = []
                    for index in range(80):
                        x = 140 + index % 120
                        user.PostMessageW(hwnd, 0x0200, 1, x | 160 << 16)
                        samples.append(gdi.GetPixel(dc, 60, 60))
                        time.sleep(0.002)
                    self.assertTrue(all(color == expected for color in samples), "an intermediate dimmed frame was visible")
                    # Shrinking must restore the old highlighted area.
                    user.PostMessageW(hwnd, 0x0200, 1, 100 | 100 << 16)
                    deadline = time.monotonic() + 2
                    while gdi.GetPixel(dc, 80, 130) != dimmed and time.monotonic() < deadline:
                        time.sleep(0.005)
                    self.assertNotEqual(gdi.GetPixel(dc, 120, 120), expected)
                    self.assertEqual(gdi.GetPixel(dc, 60, 60), expected)
                    self.assertEqual(gdi.GetPixel(dc, 80, 130), dimmed)
                finally:
                    user.ReleaseDC(hwnd, dc)
            finally:
                user.PostMessageW(hwnd, 0x0100, 0x1B, 0)
                future.result(timeout=5)

    def test_preview_surface_matches_pil_selection_preview(self):
        from unittest.mock import patch
        from PIL import Image
        from intext.capture_win import _Surface, _preview_surface_from, _selection_preview

        image = Image.new("RGB", (64, 300))
        for y in range(300):
            for x in range(64):
                # Cover black, deep shadow, boundary around luma 56, saturated blue, midtone, and white.
                if y < 60:
                    image.putpixel((x, y), (0, 0, 0))
                elif y < 120:
                    image.putpixel((x, y), (x, x * 2 % 256, 255))
                elif y < 180:
                    image.putpixel((x, y), (x, (x + 20) % 256, (x + 40) % 256))
                else:
                    image.putpixel((x, y), (200, 210, 220))
        expected = _selection_preview(image)
        surface = _Surface(image.size, image.tobytes("raw", "BGRX"))
        bright = Image.new("RGB", (32, 32), (200, 200, 200))
        bright_surface = _Surface(bright.size, bright.tobytes("raw", "BGRX"))
        try:
            # Cold path: must not import cv2/numpy before showing the capture overlay.
            with patch.dict(sys.modules, {"cv2": None, "numpy": None}):
                preview = _preview_surface_from(surface)
                try:
                    self.assertIsNotNone(preview)
                    self.assertEqual(preview.to_image().tobytes(), expected.tobytes())
                finally:
                    if preview is not None:
                        preview.close()
                self.assertIsNone(_preview_surface_from(bright_surface))
                self.assertIsNone(sys.modules["cv2"])
                self.assertIsNone(sys.modules["numpy"])

            # Warm path: when cv2 and numpy are already loaded, OpenCV produces the exact same preview.
            try:
                import cv2  # noqa: F401
                import numpy  # noqa: F401
            except ImportError:
                pass
            else:
                preview = _preview_surface_from(surface)
                try:
                    self.assertIsNotNone(preview)
                    self.assertEqual(preview.to_image().tobytes(), expected.tobytes())
                finally:
                    if preview is not None:
                        preview.close()
                self.assertIsNone(_preview_surface_from(bright_surface))
        finally:
            bright_surface.close()
            surface.close()

    def test_preview_builder_multi_strip_with_leading_and_trailing_bright_rows(self):
        from unittest.mock import patch
        from PIL import Image
        from intext.capture_win import _PreviewBuilder, _Surface, _selection_preview

        # Force multiple strips where strip 0 is bright, strip 1 has dark pixels, strip 2 is bright.
        image = Image.new("RGB", (64, 220), (220, 210, 200))
        for y in range(80, 140):
            for x in range(64):
                image.putpixel((x, y), (x % 30, (y - 80) % 25, 10))
        expected = _selection_preview(image)
        surface = _Surface(image.size, image.tobytes("raw", "BGRX"))
        try:
            with patch.dict(sys.modules, {"cv2": None, "numpy": None}):
                builder = _PreviewBuilder(surface, strip_rows=64)
                steps = 0
                while not builder.step():
                    steps += 1
                self.assertGreaterEqual(steps, 3)
                preview = builder.take()
                try:
                    self.assertIsNotNone(preview)
                    self.assertEqual(preview.to_image().tobytes(), expected.tobytes())
                finally:
                    if preview is not None:
                        preview.close()
                    builder.close()
        finally:
            surface.close()

    def test_capture_shot_skips_dwm_flush_when_wait_for_dwm_is_false(self):
        from unittest.mock import patch
        from PIL import Image
        from intext import capture_win

        rect = (0, 0, 40, 30)
        image = Image.new("RGB", rect[2:], (10, 20, 30))
        for wait_for_dwm, expected_calls in ((False, 0), (True, 1)):
            with self.subTest(wait_for_dwm=wait_for_dwm):
                frozen = capture_win._Surface(image.size, image.tobytes("raw", "BGRX"))
                with patch.object(capture_win, "_dwm_flush") as flush, \
                     patch.object(capture_win, "virtual_screen", return_value=rect), \
                     patch.object(capture_win, "_screen_surface", return_value=frozen), \
                     patch.object(capture_win, "select_region", return_value=None):
                    self.assertIsNone(capture_win.capture_shot(wait_for_dwm=wait_for_dwm))
                self.assertEqual(flush.call_count, expected_calls)

    def test_surface_select_region_shows_before_preview_finishes_and_lifts_after_idle(self):
        from ctypes import wintypes
        from unittest.mock import patch
        from PIL import Image, ImageDraw
        from intext import capture_win

        user = ctypes.WinDLL("user32", use_last_error=True)
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user.GetDC.argtypes = [wintypes.HWND]
        user.GetDC.restype = wintypes.HDC
        user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        gdi.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi.GetPixel.restype = wintypes.COLORREF

        def find():
            found = []
            def visit(hwnd, _):
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                name = ctypes.create_unicode_buffer(128)
                user.GetClassNameW(hwnd, name, len(name))
                if pid.value == os.getpid() and name.value.startswith("IntextCapture"):
                    found.append(hwnd)
                return True
            user.EnumWindows(callback_type(visit), 0)
            return found[0] if found else None

        events = []
        original_step = capture_win._PreviewBuilder.step
        original_show = capture_win.user32.ShowWindow

        def tracked_step(builder):
            events.append("step")
            return original_step(builder)

        def tracked_show(hwnd, cmd):
            if cmd == 5:
                events.append("show")
            return original_show(hwnd, cmd)

        image = Image.new("RGB", (320, 240), (250, 230, 210))
        ImageDraw.Draw(image).rectangle((0, 0, 79, 239), fill="black")
        frozen = capture_win._Surface(image.size, image.tobytes("raw", "BGRX"))
        try:
            with patch.dict(sys.modules, {"cv2": None, "numpy": None}), \
                 patch.object(capture_win._PreviewBuilder, "step", tracked_step), \
                 patch.object(capture_win.user32, "ShowWindow", side_effect=tracked_show):
                with ThreadPoolExecutor(max_workers=1) as worker:
                    future = worker.submit(capture_win.select_region, frozen, (50, 50, 320, 240))
                    deadline, hwnd = time.monotonic() + 5, None
                    while not hwnd and time.monotonic() < deadline:
                        hwnd = find()
                        time.sleep(0.01)
                    self.assertIsNotNone(hwnd)
                    try:
                        # Wait briefly for idle strip(s) to finish before dragging.
                        deadline = time.monotonic() + 2
                        while "step" not in events and time.monotonic() < deadline:
                            time.sleep(0.005)
                        user.PostMessageW(hwnd, 0x0201, 1, 20 | 20 << 16)
                        user.PostMessageW(hwnd, 0x0200, 1, 120 | 120 << 16)
                        dc = user.GetDC(hwnd)
                        self.assertTrue(dc)
                        try:
                            shadow_fill = 28 | 28 << 8 | 28 << 16
                            deadline = time.monotonic() + 2
                            while gdi.GetPixel(dc, 40, 60) != shadow_fill and time.monotonic() < deadline:
                                time.sleep(0.01)
                            self.assertEqual(gdi.GetPixel(dc, 40, 60), shadow_fill)
                        finally:
                            user.ReleaseDC(hwnd, dc)
                    finally:
                        user.PostMessageW(hwnd, 0x0100, 0x1B, 0)
                        self.assertIsNone(future.result(timeout=5))
            self.assertGreaterEqual(len(events), 2)
            self.assertEqual(events[0], "show")
            self.assertIn("step", events[1:])
        finally:
            frozen.close()

    def test_partial_opencv_initialization_falls_back_to_pil_without_error(self):
        from types import ModuleType, SimpleNamespace
        from unittest.mock import patch
        from PIL import Image
        from intext.capture_win import _Surface, _preview_surface_from, _selection_preview

        image = Image.new("RGB", (64, 64), (0, 0, 0))
        expected = _selection_preview(image)
        surface = _Surface(image.size, image.tobytes("raw", "BGRX"))
        try:
            # Case 1: cv2 in sys.modules but missing attributes (mid-import)
            partial_cv2 = ModuleType("cv2")
            partial_np = ModuleType("numpy")
            with patch.dict(sys.modules, {"cv2": partial_cv2, "numpy": partial_np}):
                preview = _preview_surface_from(surface)
                try:
                    self.assertIsNotNone(preview)
                    self.assertEqual(preview.to_image().tobytes(), expected.tobytes())
                finally:
                    if preview is not None:
                        preview.close()

            # Case 2: attributes present but importlib spec still marks _initializing=True
            initializing_cv2 = SimpleNamespace(
                __spec__=SimpleNamespace(_initializing=True),
                cvtColor=lambda *_: (_ for _ in ()).throw(AssertionError("must not call initializing cv2")),
                LUT=object(), countNonZero=object(), add=object(),
                COLOR_BGRA2GRAY=0, COLOR_GRAY2BGRA=0,
            )
            ready_np = SimpleNamespace(
                __spec__=SimpleNamespace(_initializing=False),
                frombuffer=object(), array=object(), uint8=object(),
            )
            with patch.dict(sys.modules, {"cv2": initializing_cv2, "numpy": ready_np}):
                preview = _preview_surface_from(surface)
                try:
                    self.assertIsNotNone(preview)
                    self.assertEqual(preview.to_image().tobytes(), expected.tobytes())
                finally:
                    if preview is not None:
                        preview.close()
        finally:
            surface.close()

    def test_early_drag_on_pure_black_surface_lifts_selection_before_idle_finishes(self):
        from ctypes import wintypes
        from unittest.mock import patch
        from PIL import Image
        from intext import capture_win

        user = ctypes.WinDLL("user32", use_last_error=True)
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user.GetDC.argtypes = [wintypes.HWND]
        user.GetDC.restype = wintypes.HDC
        user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        gdi.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi.GetPixel.restype = wintypes.COLORREF

        def find():
            found = []
            def visit(hwnd, _):
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                name = ctypes.create_unicode_buffer(128)
                user.GetClassNameW(hwnd, name, len(name))
                if pid.value == os.getpid() and name.value.startswith("IntextCapture"):
                    found.append(hwnd)
                return True
            user.EnumWindows(callback_type(visit), 0)
            return found[0] if found else None

        image = Image.new("RGB", (320, 240), "black")
        frozen = capture_win._Surface(image.size, image.tobytes("raw", "BGRX"))
        try:
            # Stall idle stepping so the drag starts with zero strips processed beforehand.
            with patch.dict(sys.modules, {"cv2": None, "numpy": None}), \
                 patch.object(capture_win._PreviewBuilder, "step", lambda _self: False):
                with ThreadPoolExecutor(max_workers=1) as worker:
                    future = worker.submit(capture_win.select_region, frozen, (50, 50, 320, 240))
                    deadline, hwnd = time.monotonic() + 5, None
                    while not hwnd and time.monotonic() < deadline:
                        hwnd = find()
                        time.sleep(0.01)
                    self.assertIsNotNone(hwnd)
                    try:
                        user.PostMessageW(hwnd, 0x0201, 1, 20 | 20 << 16)
                        user.PostMessageW(hwnd, 0x0200, 1, 140 | 140 << 16)
                        dc = user.GetDC(hwnd)
                        self.assertTrue(dc)
                        try:
                            shadow_fill = 28 | 28 << 8 | 28 << 16
                            deadline = time.monotonic() + 2
                            while gdi.GetPixel(dc, 60, 60) != shadow_fill and time.monotonic() < deadline:
                                time.sleep(0.01)
                            self.assertEqual(gdi.GetPixel(dc, 60, 60), shadow_fill)
                            self.assertEqual(gdi.GetPixel(dc, 10, 10), 0)
                        finally:
                            user.ReleaseDC(hwnd, dc)
                    finally:
                        user.PostMessageW(hwnd, 0x0100, 0x1B, 0)
                        self.assertIsNone(future.result(timeout=5))
        finally:
            frozen.close()

    def test_early_freehand_drag_on_pure_black_surface_lifts_and_releases_gdi_objects(self):
        import gc
        from ctypes import wintypes
        from unittest.mock import patch
        from PIL import Image
        from intext import capture_win

        user = ctypes.WinDLL("user32", use_last_error=True)
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user.GetDC.argtypes = [wintypes.HWND]
        user.GetDC.restype = wintypes.HDC
        user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        user.GetGuiResources.restype = wintypes.DWORD
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        gdi.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi.GetPixel.restype = wintypes.COLORREF

        def find():
            found = []
            def visit(hwnd, _):
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                name = ctypes.create_unicode_buffer(128)
                user.GetClassNameW(hwnd, name, len(name))
                if pid.value == os.getpid() and name.value.startswith("IntextCapture"):
                    found.append(hwnd)
                return True
            user.EnumWindows(callback_type(visit), 0)
            return found[0] if found else None

        original_step = capture_win._PreviewBuilder.step

        def defer_idle_step(builder):
            # Only skip idle stepping in select_region so draw_frame must finish the preview.
            if sys._getframe(1).f_code.co_name == "select_region":
                return False
            return original_step(builder)

        image = Image.new("RGB", (320, 240), "black")
        proc = kernel.GetCurrentProcess()

        def run_once():
            frozen = capture_win._Surface(image.size, image.tobytes("raw", "BGRX"))
            try:
                with patch.dict(sys.modules, {"cv2": None, "numpy": None}), \
                     patch.object(capture_win._PreviewBuilder, "step", defer_idle_step):
                    with ThreadPoolExecutor(max_workers=1) as worker:
                        future = worker.submit(capture_win.select_region, frozen, (50, 50, 320, 240))
                        deadline, hwnd = time.monotonic() + 5, None
                        while not hwnd and time.monotonic() < deadline:
                            hwnd = find()
                            time.sleep(0.01)
                        self.assertIsNotNone(hwnd)
                        try:
                            # Hold Ctrl (MK_CONTROL = 8) from the start of the drag.
                            user.PostMessageW(hwnd, 0x0201, 1 | 8, 25 | 25 << 16)
                            user.PostMessageW(hwnd, 0x0200, 1 | 8, 130 | 25 << 16)
                            user.PostMessageW(hwnd, 0x0200, 1 | 8, 130 | 130 << 16)
                            user.PostMessageW(hwnd, 0x0200, 1 | 8, 25 | 130 << 16)
                            dc = user.GetDC(hwnd)
                            self.assertTrue(dc)
                            try:
                                shadow_fill = 28 | 28 << 8 | 28 << 16
                                deadline = time.monotonic() + 2
                                while gdi.GetPixel(dc, 75, 75) != shadow_fill and time.monotonic() < deadline:
                                    time.sleep(0.01)
                                self.assertEqual(gdi.GetPixel(dc, 75, 75), shadow_fill)
                                self.assertEqual(gdi.GetPixel(dc, 10, 10), 0)
                            finally:
                                user.ReleaseDC(hwnd, dc)
                        finally:
                            user.PostMessageW(hwnd, 0x0100, 0x1B, 0)
                            self.assertIsNone(future.result(timeout=5))
            finally:
                frozen.close()

        # Warm one run so GDI+ one-time caches stabilize, then check 2 consecutive runs leak 0 GDI objects.
        run_once()
        gc.collect()
        before = user.GetGuiResources(proc, 0)
        run_once()
        run_once()
        gc.collect()
        after = user.GetGuiResources(proc, 0)
        self.assertEqual(after - before, 0)

    def test_preview_failure_falls_back_to_original_without_aborting_capture(self):
        from ctypes import wintypes
        from unittest.mock import patch
        from PIL import Image
        from intext import capture_win

        user = ctypes.WinDLL("user32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

        def find():
            found = []
            def visit(hwnd, _):
                pid = wintypes.DWORD()
                user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                name = ctypes.create_unicode_buffer(128)
                user.GetClassNameW(hwnd, name, len(name))
                if pid.value == os.getpid() and name.value.startswith("IntextCapture"):
                    found.append(hwnd)
                return True
            user.EnumWindows(callback_type(visit), 0)
            return found[0] if found else None

        image = Image.new("RGB", (320, 240), "black")
        frozen = capture_win._Surface(image.size, image.tobytes("raw", "BGRX"))
        try:
            with patch.object(capture_win._PreviewBuilder, "_process_strip", side_effect=RuntimeError("boom")):
                with ThreadPoolExecutor(max_workers=1) as worker:
                    future = worker.submit(capture_win.select_region, frozen, (50, 50, 320, 240))
                    deadline, hwnd = time.monotonic() + 5, None
                    while not hwnd and time.monotonic() < deadline:
                        hwnd = find()
                        time.sleep(0.01)
                    self.assertIsNotNone(hwnd)
                    user.PostMessageW(hwnd, 0x0201, 1, 20 | 20 << 16)
                    user.PostMessageW(hwnd, 0x0200, 1, 120 | 100 << 16)
                    user.PostMessageW(hwnd, 0x0202, 0, 120 | 100 << 16)
                    selection = future.result(timeout=5)
                    self.assertIsNotNone(selection)
                    self.assertEqual(selection.rect, (70, 70, 101, 81))
        finally:
            frozen.close()
