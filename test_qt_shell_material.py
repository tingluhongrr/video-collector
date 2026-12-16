"""Exercise shell navigation and the optional material and motion effects."""
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QAbstractAnimation, QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QLineEdit, QMenuBar, QVBoxLayout, QWidget
from shiboken6 import isValid

from qt_app import create_application
from qt_appearance import SystemEffects
from qt_shell import GlassMenu, WorkbenchShell
from site_config import default_config


class ShellMaterialTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application()

    def setUp(self):
        config = default_config()
        config['appearance'].update(motion='full', material='auto')
        effects = patch('qt_appearance.system_effects', return_value=SystemEffects())
        effects.start()
        self.addCleanup(effects.stop)
        self.shell = WorkbenchShell(config, lambda: True)
        self.addCleanup(self.close_shell)
        self.shell.set_page('collect', '视频采集', '', QWidget())
        self.shell.set_page('queue', '下载队列', '查看当前任务进度', QWidget())
        self.shell.show()
        QTest.qWait(160)

    def close_shell(self):
        self.shell.close()
        self.shell.deleteLater()
        self.app.processEvents()

    def test_toolbar_executes_context_actions_without_a_menu_bar(self):
        shell = self.shell
        calls = []
        shell.set_navigation_action('logs', lambda: calls.append('logs'))
        self.assertIsNone(shell.findChild(QMenuBar))
        self.assertTrue(shell.toolbar.isVisible())
        self.assertEqual(shell.page_heading.text(), '视频采集')
        shell.toolbar_buttons['logs'].click()
        self.assertEqual(calls, ['logs'])
        shell.toolbar_buttons['queue'].click()
        self.assertEqual(shell.active_page, 'queue')
        self.assertEqual(shell.page_heading.text(), '下载队列')
        self.assertTrue(shell._page_fade.isVisible())
        QTest.qWait(185)
        self.assertFalse(shell._page_fade.isVisible())
        self.assertTrue(shell.toolbar_buttons['collect'].isVisible())
        self.assertFalse(shell.toolbar_buttons['queue'].isVisible())

    def test_sidebar_easing_keeps_the_expanded_width(self):
        shell = self.shell
        open_width = shell.sidebar.width()
        target = shell.metrics.px(64)
        self.assertGreater(open_width, target)
        shell.sidebar_toggle.click()
        self.assertTrue(shell.config['layout']['sidebar_collapsed'])
        self.assertEqual(shell._sidebar_animation.state(), QAbstractAnimation.State.Running)
        self.assertEqual(shell._sidebar_animation.startValue(), open_width)
        self.assertEqual(shell._sidebar_animation.endValue(), target)
        QTest.qWait(240)
        self.assertEqual(shell.sidebar.width(), target)
        self.assertFalse(shell.brand_text.isVisible())
        shell.sidebar_toggle.click()
        QTest.qWait(240)
        self.assertEqual(shell.sidebar.width(), open_width)
        self.assertTrue(shell.brand_text.isVisible())
        self.assertIn('Ctrl+Shift+S', shell.sidebar_action.toolTip())

    def test_glass_menu_bounds_and_releases_its_blur_when_closed(self):
        shell = self.shell
        menu = shell.theme_menu
        anchor = shell.mapToGlobal(QPoint(260, 50))
        menu.popup_at(anchor)
        try:
            self.assertTrue(menu.isVisible())
            self.assertFalse(menu._backdrop.isNull())
            self.assertLessEqual(menu._backdrop.width(), menu.sizeHint().width() // 6)
            self.assertLessEqual(menu._backdrop.height(), menu.sizeHint().height() // 6)
            menu.setActiveAction(shell.theme_actions['dark'])
            QTest.keyClick(menu, Qt.Key.Key_Return)
            self.assertEqual(shell.config['theme'], 'dark')
            self.assertFalse(menu.isVisible())
        finally:
            menu.hide()
        self.assertIsNone(menu._backdrop)
        shell.config['appearance']['material'] = 'solid'
        shell.apply_appearance()
        menu.popup_at(anchor)
        try:
            self.assertIsNone(menu._backdrop)
        finally:
            menu.hide()

    def test_transient_popup_dispatches_action_then_releases_qt_object(self):
        shell = self.shell
        menu = GlassMenu(shell, shell.stack)
        called = []
        action = menu.addAction('打开目录', lambda: called.append(True))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup_at(shell.mapToGlobal(QPoint(280, 90)))
        menu.setActiveAction(action)
        QTest.keyClick(menu, Qt.Key.Key_Return)
        self.assertEqual(called, [True])
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(isValid(menu))

    def test_reduced_motion_and_solid_material_have_immediate_fallbacks(self):
        shell = self.shell
        shell.config['appearance'].update(motion='reduced', material='solid')
        shell.apply_appearance()
        self.assertFalse(shell.metrics.animations_enabled)
        self.assertFalse(shell.metrics.glass_enabled)
        shell.sidebar_toggle.click()
        self.assertEqual(shell.sidebar.width(), shell.metrics.px(64))
        self.assertEqual(shell._sidebar_animation.state(), QAbstractAnimation.State.Stopped)
        shell.toolbar_buttons['queue'].click()
        self.assertFalse(shell._page_fade.isVisible())
        self.assertFalse(shell.toolbar.grab().isNull())
        for name in ('play', 'external', 'folder'):
            self.assertFalse(shell.themed_icon(name).isNull())

    def test_existing_and_new_dialog_controls_repaint_in_current_theme(self):
        def open_field(parent):
            dialog = QDialog(parent)
            field = QLineEdit(dialog)
            QVBoxLayout(dialog).addWidget(field)
            dialog.show()
            self.addCleanup(dialog.close)
            return field

        def field_color(field):
            self.app.processEvents()
            image = field.grab().toImage()
            return image.pixelColor(image.width() // 2, image.height() // 2).name()

        self.shell.set_theme('light')
        existing = open_field(self.shell)
        self.assertEqual(field_color(existing), self.shell.metrics.colors.field)
        self.shell.set_theme('dark')
        self.assertEqual(field_color(existing), self.shell.metrics.colors.field)
        independent = open_field(None)
        self.assertEqual(field_color(independent), self.shell.metrics.colors.field)
        self.shell.set_theme('light')
        self.assertEqual(field_color(independent), self.shell.metrics.colors.field)
