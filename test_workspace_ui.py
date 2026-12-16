"""Workspace contracts: real event display, multi-selection and compact queue."""
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_gui import make_test_app, destroy_root, assert_fully_visible


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.attributes('-alpha', 0)
        self.app = make_test_app(self.root)
        self.addCleanup(lambda: destroy_root(self.root))
        save = patch('gui.save_config')
        save.start()
        self.addCleanup(save.stop)

    def populate(self, count=3, start=0):
        for index in range(start, start + count):
            key = str(index)
            url = f'https://www.youtube.com/watch?v=example{index}'
            data = dict(title='完整视频标题' * 20, uploader='作者甲', duration=125,
                        qualities=[{'label': '720P', 'height': 720}], platform='youtube', url=url)
            self.app.items[key] = dict(url=url, preview=data, quality='720')
            self.app.tree.insert('', 'end', iid=key, values=(data['title'], '待下载'))
        self.app.refresh_queue()

    def test_queue_is_compact_table_without_images_and_keeps_full_title(self):
        self.populate()
        app = self.app
        self.assertEqual(tuple(map(str, app.tree['show'])), ('headings',))
        self.assertEqual(tuple(app.tree['displaycolumns']), ('selected', 'title', 'author', 'duration', 'status', 'more'))
        self.assertEqual(app.tree.set('0', 'author'), '作者甲')
        self.assertEqual(app.tree.set('0', 'duration'), '02:05')
        self.assertTrue(app.tree.set('0', 'title').endswith('…'))
        self.assertEqual(app.items['0']['preview']['title'], '完整视频标题' * 20)
        self.assertTrue(all(not app.tree.item(key, 'image') for key in app.tree.get_children()))

    def test_queue_scrollbars_only_show_for_the_overflowing_axis(self):
        app = self.app
        self.root.deiconify()
        self.root.geometry('1240x840')

        def assert_bars(*, vertical=False, horizontal=False):
            self.root.update()
            self.assertEqual(bool(app.queue_vscroll.winfo_ismapped()), vertical)
            self.assertEqual(bool(app.queue_hscroll.winfo_ismapped()), horizontal)

        assert_bars()
        self.assertTrue(app.queue_empty.winfo_ismapped())
        self.populate(count=1)
        assert_bars()
        self.assertFalse(app.queue_empty.winfo_ismapped())
        self.populate(count=2, start=1)
        assert_bars()

        self.populate(count=40, start=3)
        assert_bars(vertical=True)
        app.queue_vscroll.tk.call(app.queue_vscroll.cget('command'), 'moveto', 1)
        self.root.update()
        self.assertGreater(app.tree.yview()[0], 0)

        app.tree.column('author', width=720)
        assert_bars(vertical=True, horizontal=True)
        app.queue_hscroll.tk.call(app.queue_hscroll.cget('command'), 'moveto', 1)
        self.root.update()
        self.assertGreater(app.tree.xview()[0], 0)
        queue_hbars = [widget for widget in app.tree.master.winfo_children()
                       if widget.winfo_class() == 'TScrollbar' and str(widget['orient']) == 'horizontal']
        self.assertEqual(queue_hbars, [app.queue_hscroll])

        app.tree.column('author', width=80)
        assert_bars(vertical=True)
        app.tree.delete(*app.tree.get_children())
        app.items.clear()
        app.refresh_queue()
        assert_bars()
        self.assertTrue(app.queue_empty.winfo_ismapped())

    def test_empty_queue_hides_horizontal_scroll_even_with_wide_columns(self):
        app = self.app
        self.root.deiconify()
        self.root.geometry('1240x840')
        self.root.update()
        app.tree.column('author', width=720)
        self.root.update()
        self.assertLess(app.tree.xview()[1], 1.0)
        self.assertFalse(app.queue_hscroll.winfo_ismapped())

        self.populate(count=1)
        self.root.update()
        self.assertTrue(app.queue_hscroll.winfo_ismapped())
        self.assertFalse(app.queue_vscroll.winfo_ismapped())

        app.tree.delete('0')
        app.items.clear()
        app.refresh_queue()
        self.root.update()
        self.assertFalse(app.queue_hscroll.winfo_ismapped())

    def test_resize_rechecks_both_axes_without_old_scrollbar_space(self):
        self.populate()
        app = self.app
        tree, table = app.tree, app.tree.master
        self.root.deiconify()
        self.root.geometry('1240x840')
        self.root.update()
        row_height = int(ttk.Style(self.root).lookup('Queue.Treeview', 'rowheight'))
        fit_width = sum(tree.column(name, 'minwidth') for name in app.queue_columns)
        fit_height = tree.winfo_reqheight() - (int(tree['height']) - len(app.items)) * row_height
        table.grid_propagate(False)
        table.grid_configure(sticky='nw')
        table.configure(width=fit_width - 12, height=fit_height - 12)
        self.root.update()
        self.assertTrue(app.queue_hscroll.winfo_ismapped())
        self.assertTrue(app.queue_vscroll.winfo_ismapped())

        table.configure(width=fit_width, height=fit_height)
        self.root.update()
        self.assertFalse(app.queue_hscroll.winfo_ismapped())
        self.assertFalse(app.queue_vscroll.winfo_ismapped())

    def test_selected_download_uses_all_checked_rows_and_all_uses_full_queue(self):
        self.populate()
        app = self.app
        app.tree.selection_set(('0', '2'))
        app.queue_selection_changed()
        self.assertEqual(app.tree.set('0', 'selected'), '☑')
        self.assertEqual(app.tree.set('1', 'selected'), '☐')
        with patch.object(app, 'start_download_jobs') as start:
            app.download_button.invoke()
            self.assertEqual([key for key, _ in start.call_args.args[0]], ['0', '2'])
            app.all_button.invoke()
            self.assertEqual([key for key, _ in start.call_args.args[0]], ['0', '1', '2'])
        app.select_all()
        self.assertEqual(len(app.tree.selection()), 3)
        app.remove_selected()
        self.assertFalse(app.items)
        self.assertFalse(app.tree.get_children())

    def test_pause_snapshot_protects_queue_removal(self):
        self.populate()
        app = self.app
        app.tree.selection_set('0')
        app.paused_jobs = [('0', dict(app.items['0']))]
        app.remove_selected()
        self.assertIn('0', app.items)
        app.paused_jobs = []
        app.running = True
        app.remove_selected()
        self.assertIn('0', app.items)

    def test_segments_replace_progress_in_place_and_clear_for_other_protocols(self):
        self.populate()
        app = self.app
        self.root.deiconify()
        self.root.update()
        event = dict(stage='downloading', index=1, count=3, key='0', total=400, downloaded=100,
                     collector_transfer_mode='segmented', collector_segments=[{'downloaded': i * 10, 'total': 100} for i in range(4)])
        app.show_progress(event)
        self.root.update_idletasks()
        self.assertEqual(len(app.segment_values), 4)
        self.assertEqual(len(app.segment_canvas.find_withtag('segment-track')), 4)
        self.assertTrue(app.segment_row.winfo_ismapped())
        self.assertIs(app.segment_row.master, app.progress_slot)
        self.assertIs(app.progress.master, app.progress_slot)
        for key in ('row', 'column'):
            self.assertEqual(app.segment_row.grid_info()[key], app.progress.grid_info()[key])
        self.assertEqual(app.current_task.get(), app.items['0']['preview']['title'])
        app.show_progress({**event, 'collector_transfer_mode': 'ordinary', 'collector_segments': []})
        self.assertFalse(app.segment_values)
        self.assertFalse(app.segment_row.winfo_manager())
        self.assertTrue(app.progress.winfo_ismapped())
        self.assertEqual(app.progress['value'], 25)
        self.assertIn('常规下载', app.transfer_summary.get())
        app.show_progress(event)
        app.show_progress({**event, 'filename': 'fragments.webm', 'collector_transfer_mode': None, 'collector_segments': []})
        self.assertFalse(app.segment_values)
        self.assertFalse(app.segment_row.winfo_manager())
        self.assertFalse(app.segment_canvas.find_withtag('segment-track'))
        self.assertNotIn('HTTP', app.transfer_summary.get())
        app.show_progress(dict(stage='verifying', index=1, count=3, key='0'))
        self.assertIn('校验', app.transfer_summary.get())
        app.show_progress(dict(stage='failed', index=1, count=3, key='0', error='FFmpeg 校验失败'))
        self.assertIn('FFmpeg 校验失败', app.progress_detail.get())
        self.assertFalse(app.segment_values)

    def test_queue_checkbox_click_preserves_other_checked_rows(self):
        self.populate()
        app = self.app
        self.root.deiconify()
        self.root.update()
        app.tree.selection_set('0')
        box = app.tree.bbox('1', 'selected')
        app.tree.event_generate('<Button-1>', x=box[0] + 8, y=box[1] + box[3] // 2)
        self.root.update()
        self.assertEqual(set(app.tree.selection()), {'0', '1'})
        self.assertEqual(app.tree.set('1', 'selected'), '☑')

    def test_tabs_switch_without_losing_download_options(self):
        self.populate()
        app = self.app
        app.tree.selection_set('0')
        app.queue_selection_changed()
        before = app.output.get(), app.quality.get(), app.mode.get()
        self.assertEqual([app.detail_tabs.tab(tab, 'text') for tab in app.detail_tabs.tabs()],
                         ['下载设置', '文件位置'])
        for tab in app.detail_tabs.tabs():
            app.detail_tabs.select(tab)
            self.root.update_idletasks()
        self.assertEqual((app.output.get(), app.quality.get(), app.mode.get()), before)

    def test_mixed_selection_can_download_when_failed_row_has_focus(self):
        self.populate()
        app = self.app
        app.items['0'].pop('preview')
        app.tree.selection_set(('0', '1'))
        app.tree.focus('0')
        app.queue_selection_changed()
        self.assertEqual(str(app.download_button['state']), 'normal')
        with patch.object(app, 'start_download_jobs') as start:
            app.download_button.invoke()
        self.assertEqual([key for key, _ in start.call_args.args[0]], ['1'])

    def test_disabled_download_hover_explains_unchecked_and_clears_when_ready(self):
        self.populate()
        app = self.app
        app.update_buttons()
        self.root.deiconify()
        self.root.update()
        self.assertEqual(str(app.download_button['state']), 'disabled')
        self.assertEqual(str(app.all_button['state']), 'normal')

        button = app.download_button
        schedule = button.after
        with patch.object(button, 'after', side_effect=lambda _, callback: schedule('idle', callback)):
            button.event_generate('<Enter>')
            self.root.update_idletasks()
        popups = [child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel)]
        self.assertEqual(len(popups), 1)
        self.assertEqual(popups[0].winfo_children()[0].cget('text'), '请先勾选队列项目。')

        app.items['0']['cover_cancelled'] = True
        app.tree.selection_set('0')
        app.queue_selection_changed()
        self.assertEqual(str(button['state']), 'normal')
        self.assertFalse(popups[0].winfo_exists())

    def test_pending_download_buttons_and_queue_menu_explain_same_blocker(self):
        self.populate()
        app = self.app
        video = app.items['0']['preview']
        for item in app.items.values():
            item.pop('preview')
            item['info_pending'] = True
            item['cover_cancelled'] = True
        self.root.deiconify()
        self.root.update()

        box = app.tree.bbox('0')
        event = SimpleNamespace(y=box[1] + box[3] // 2, x_root=0, y_root=0)

        def menu_for_row():
            menu_entries = []

            def capture(menu, *_):
                menu_entries.extend((menu.entrycget(index, 'label'), menu.entrycget(index, 'state'))
                                    for index in range(menu.index('end') + 1) if menu.type(index) == 'command')

            with patch.object(tk.Menu, 'tk_popup', capture):
                app.queue_menu(event)
            return menu_entries

        actions = menu_for_row()
        self.assertEqual(str(app.download_button['state']), 'disabled')
        self.assertEqual(str(app.all_button['state']), 'disabled')
        self.assertEqual(app.download_selected_hint.get(), '解析完成后即可下载。')
        self.assertEqual(app.download_all_hint.get(), '解析完成后即可下载。')
        self.assertEqual(actions[0], ('下载所选（解析完成后即可下载）', 'disabled'))
        self.assertIn(('重新下载（解析完成后即可下载）', 'disabled'), actions)

        app.items['0'].update(preview=video, info_pending=False)
        actions = menu_for_row()
        self.assertEqual(str(app.download_button['state']), 'normal')
        self.assertEqual(str(app.all_button['state']), 'normal')
        self.assertEqual(app.download_selected_hint.get(), '')
        self.assertEqual(app.download_all_hint.get(), '')
        self.assertEqual(actions[0], ('下载所选', 'normal'))

    def test_pause_clears_old_transfer_speed_and_segment_summary(self):
        app = self.app
        app.show_progress(dict(stage='downloading', index=1, count=1, total=200, downloaded=50,
            speed=1000000, eta=10, collector_transfer_mode='segmented',
            collector_segments=[{'downloaded': 25, 'total': 100}] * 2))
        app.running, app.task_kind = True, 'download'
        app.request_pause()
        self.assertFalse(app.segment_values)
        self.assertNotIn('HTTP', app.transfer_summary.get())
        self.assertNotIn('/s', app.transfer_summary.get())

    def test_integrated_progress_stays_usable_at_minimum_size(self):
        app = self.app
        self.root.tk.call('tk', 'scaling', 2.0)
        app.style()
        self.root.deiconify()
        self.root.geometry('960x600')
        self.root.update()
        app.show_segments('segmented', [{'downloaded': i, 'total': 16} for i in range(16)])
        self.root.update()
        for widget in (app.pause_button, app.stop_button, app.download_button,
                       app.all_button, app.preview_button, app.output_button, app.open_button):
            assert_fully_visible(self, widget)
        self.assertGreaterEqual(app.tree.winfo_height(), 68)
        self.assertEqual(len(app.segment_canvas.find_withtag('segment-track')), 16)
        self.assertTrue(app.segment_canvas.winfo_ismapped())
        self.assertNotIn('downloads', app.nav_buttons)
        self.assertFalse(hasattr(app, 'expand_button'))
        self.assertFalse(hasattr(app, 'download_details'))
        app.show_segments('ordinary', [])
        self.assertFalse(app.segment_row.winfo_manager())
        self.assertTrue(app.progress.winfo_ismapped())

    def test_cover_is_above_information_without_duplicate_information_tab(self):
        self.populate()
        app = self.app
        app.tree.selection_set('0')
        app.queue_selection_changed()
        self.root.deiconify()
        self.root.update()

        def is_inside(widget, container):
            while widget is not None:
                if widget is container:
                    return True
                widget = getattr(widget, 'master', None)
            return False

        self.assertTrue(is_inside(app.cover, app.cover_section))
        for widget in (app.title_label, app.author_label, app.platform_label,
                       app.available_quality, app.description):
            self.assertTrue(is_inside(widget, app.information_section))
            self.assertFalse(is_inside(widget, app.cover_section))
        self.assertLessEqual(app.cover_section.winfo_rooty() + app.cover_section.winfo_height(),
                             app.information_section.winfo_rooty())
        self.assertNotIn('视频信息', [app.detail_tabs.tab(tab, 'text') for tab in app.detail_tabs.tabs()])

    def test_workspace_halves_and_left_third_follow_window_resize(self):
        app = self.app
        self.root.deiconify()
        for geometry in ('960x600', '1240x840', '1440x900'):
            with self.subTest(geometry=geometry):
                self.root.geometry(geometry)
                self.root.update()
                panes = [self.root.nametowidget(path) for path in app.workspace_split.panes()]
                self.assertAlmostEqual(panes[0].winfo_width(), panes[1].winfo_width(), delta=2)
                available = app.left_workspace.winfo_height() - 10
                self.assertAlmostEqual(app.link_card.winfo_height(), available / 3, delta=2)
                self.assertAlmostEqual(app.queue_card.winfo_height(), 2 * available / 3, delta=2)


if __name__ == '__main__':
    unittest.main()
