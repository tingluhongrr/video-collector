"""Detailed download queue for tasks submitted to the downloader."""
from pathlib import Path

from PySide6.QtWidgets import QComboBox

from queue_store import FINISHED
from download_checks import FAILURES, failure_kind
from qt_collection import ActionRows, TasksPage, STAGES, button, duration, fraction, label, location, open_path, size
from qt_progress import TransferMeter
from qt_monitor import SpeedChart
from localization import format_count, language, tr


class TransferPage(TasksPage):
    def __init__(self, shell, workflow, show_logs):
        super().__init__(shell, workflow, transfer=True)
        self._groups = []
        self.setObjectName('queuePage')
        summary = self.section()
        self.transfer_title = label(tr('下载队列为空'), 'section')
        self.transfer_detail = label(tr('开始下载后，这里会显示传输进度。'))
        self.transfer_counts = label()
        self.progress = TransferMeter(shell)
        self.progress.setTextVisible(True)
        self.progress.setObjectName('transferProgress')
        self.segments = label()
        self.speed_chart = SpeedChart(shell)
        for widget in (self.transfer_title, self.transfer_counts, self.transfer_detail, self.progress,
                       self.segments, self.speed_chart):
            summary.addWidget(widget)
        self.pause = button(tr('暂停'), workflow.request_pause)
        self.stop = button(tr('取消批次'), workflow.request_stop, 'danger')
        self.add_task = button(tr('添加任务'), self.focus_input, 'primary')
        self.actions_row(summary, self.add_task, self.pause, self.stop, button(tr('日志'), show_logs))
        self.storage_note = label()
        summary.addWidget(self.storage_note)
        listing = self.section()
        self.state_filter = QComboBox()
        self.state_filter.setAccessibleName(tr('按下载状态筛选'))
        for title, states in ((tr('全部任务'), None), (tr('等待与暂停'), {'download_waiting', 'paused'}),
                              (tr('正在下载'), {'download_active'}), (tr('待确认画质'), {'quality_pending'}),
                              (tr('失败与缺失'), {'failed', 'missing_file'}), (tr('已完成'), FINISHED),
                              (tr('取消与跳过'), {'cancelled', 'quality_skipped'})):
            self.state_filter.addItem(title, states)
        self.state_filter.insertSeparator(self.state_filter.count())
        for kind, title in FAILURES.items():
            self.state_filter.addItem(tr('失败') + ' · ' + tr(title), kind)
        self.state_filter.currentIndexChanged.connect(lambda: self.refresh())
        self.moves = {action: button(title, lambda _, move=action: workflow.move_waiting(self.keys(), move))
                      for action, title in (('first', tr('优先下载')), ('up', tr('上移')), ('down', tr('下移')))}
        self.clear_completed = button(tr('清除已完成'), lambda: workflow.remove_downloads(workflow.completed_keys()),
                                      'subtle')
        self.actions_row(listing, self.state_filter, *self.moves.values(), self.clear_completed)
        listing.addWidget(self.empty)
        listing.addWidget(self.table)
        self.remove_button = button(tr('移除所选'), lambda: workflow.remove_downloads(self.keys()))
        self.open_button = button(tr('打开文件'), self.open_file)
        self.locate_button = button(tr('打开目录'), self.open_directory)
        self.retry_button = button(tr('重试所选'), self.retry_download)
        self.retry_all_button = button(tr('重试全部失败项'), self.retry_filtered)
        self.redownload_button = button(tr('重新下载'), self.redownload)
        self.actions_row(listing, button(tr('全选'), self.table.selectAll), self.remove_button,
                         self.retry_button, self.retry_all_button, self.open_button, self.locate_button,
                         self.redownload_button)
        self.accept_quality = button(tr('按可用画质下载'), lambda: workflow.resolve_quality(self.keys(), True), 'primary')
        self.skip_quality = button(tr('跳过所选'), lambda: workflow.resolve_quality(self.keys(), False))
        self.actions_row(listing, self.accept_quality, self.skip_quality)
        self.result = label()
        listing.addWidget(self.result)
        self.layout_root.addStretch(1)
        self.resize_controls()

    def actions_row(self, parent, *widgets):
        actions = ActionRows(widgets)
        self._groups.append(actions)
        parent.addWidget(actions)
        return actions

    def resize_controls(self):
        super().resize_controls()
        px = self.shell.metrics.px
        for layout in self._cards:
            layout.setSpacing(px(7))
            layout.setContentsMargins(px(14), px(11), px(14), px(11))
        for group in self._groups:
            group.set_spacing(px(6))

    def focus_input(self):
        self.shell.navigate('collect')
        self.shell.collection.links.setFocus()
        self.shell.collection.links.selectAll()

    def matching_rows(self):
        states = self.state_filter.currentData()
        self.empty.setText(tr('没有符合筛选条件的任务。') if states else tr('点击“添加任务”粘贴并解析视频链接。'))
        if isinstance(states, str):
            return (key for key, row in self.records.items() if row['state'] == 'failed'
                    and failure_kind(row.get('download_result') or {}) == states)
        return (key for key, row in self.records.items() if not states or row['state'] in states)

    def retry_filtered(self):
        kind = self.state_filter.currentData()
        if isinstance(kind, str):
            self.workflow.retry_failure_category(kind)
        else:
            self.workflow.retry_all_failed()

    @property
    def records(self):
        return self.workflow.downloads

    def selected_record(self):
        keys = self.keys()
        return self.records.get(keys[0], {}) if keys else {}

    def open_file(self):
        files, _ = location(self.selected_record())
        if files:
            open_path(self.shell, files[0])

    def open_directory(self):
        _, directory = location(self.selected_record())
        if directory:
            open_path(self.shell, directory)

    def redownload(self):
        self.workflow.start_download(self.keys()[:1], force=True)

    def retry_download(self):
        if keys := self.keys():
            self.workflow.retry_download(keys[0])

    def update_transfer(self):
        workflow = self.workflow
        counts = workflow.download_counts()
        current_download = workflow.current_download or {}
        current = current_download.get('progress', {})
        state = current_download.get('state')
        stage = current.get('stage')
        downloading = state == 'download_active' and stage == 'downloading' and not workflow.stop.is_set()
        self.speed_chart.refresh(workflow.speed_samples if workflow.speed_key in self.records else (), downloading)
        active_transfer = state in ('download_active', 'download_waiting')
        self.progress.setVisible(active_transfer or state == 'paused')
        progress = fraction(current.get('downloaded'), current.get('total'))
        if downloading and progress is not None:
            self.progress.set_progress(progress)
        elif active_transfer:
            self.progress.set_progress(None, busy=True)
        else:
            self.progress.set_progress(progress, tone='warning' if state == 'paused' else '')
        if current_download:
            self.transfer_title.setText(self.title_for(current_download))
        else:
            self.transfer_title.setText(tr('队列概览') if self.records else tr('下载队列为空'))
        self.transfer_title.setToolTip(self.transfer_title.text())
        stats = (('waiting', tr('等待')), ('active', tr('处理中')), ('paused', tr('已暂停')),
                 ('quality_pending', tr('待确认画质')), ('quality_skipped', tr('画质已跳过')),
                 ('failed', tr('失败')), ('missing', tr('原文件未找到')), ('completed', tr('已完成')), ('cancelled', tr('已取消')))
        parts = [f'{counts[key]} {label.lower()}' if language() == 'en' else f'{label} {counts[key]}'
                 for key, label in stats if counts[key]]
        completed = {}
        unknown = 0
        for key, row in self.records.items():
            if row.get('state') == 'downloaded':
                lengths = self.verified_sizes(key, row.get('download_result') or {})
                completed.update(lengths)
                unknown += int(not lengths)
        if completed:
            parts.append(tr('已下载视频合计 {0}').format(size(sum(completed.values()))))
        if unknown:
            parts.append(tr('{0} 项大小未知').format(unknown))
        self.transfer_counts.setText(tr('共 {0} 项').format(len(self.records)) + (' · ' + ' · '.join(parts) if parts else ''))
        self.transfer_counts.setVisible(bool(self.records))
        detail = [tr(current_download['status'])] if current_download else []
        if active_transfer and workflow.stop.is_set():
            detail = [tr('正在暂停') if workflow.pause.is_set() else tr('正在取消')]
        elif state == 'download_active':
            detail[0] = tr(STAGES.get(stage, detail[0]))
        if active_transfer and current.get('index') and current.get('count'):
            detail.append(tr('队列进度 {0} / {1}').format(current['index'], current['count']))
        if downloading:
            detail.append(size(current.get('downloaded')) + ' / ' + size(current.get('total')))
            if current.get('speed') is not None:
                detail.append(size(current['speed']) + '/s')
            if current.get('eta') is not None:
                detail.append(tr('剩余 ') + duration(current['eta']))
        if active_transfer and current.get('detail'):
            detail.append(str(current['detail']))
        self.transfer_detail.setText(' · '.join(detail))
        self.transfer_detail.setVisible(active_transfer)
        parts = (current.get('collector_segments') or []) if downloading else []
        parts = [fraction(part.get('downloaded'), part.get('total')) for part in parts]
        self.segments.setVisible(bool(parts))
        self.segments.setText(tr('HTTP 分段  ') + ' · '.join(f'{part}%' if part is not None else '—' for part in parts))
        self.pause.setText(tr('继续下载') if workflow.paused_jobs and not workflow.running else tr('暂停'))
        note = workflow.queue_warning
        if not note and workflow.paused_jobs:
            note = tr('可先调整顺序或追加视频，再继续下载。')
        self.storage_note.setText(note)
        self.storage_note.setVisible(bool(note))
        self.enable(self.add_task, '' if workflow.can_preview else tr('请等待当前操作结束。'))
        self.enable(self.pause, '' if workflow.can_pause else tr('当前没有可暂停或继续的下载。'))
        self.enable(self.stop, '' if workflow.can_stop_download else tr('当前没有可取消的下载批次。'))

    def update_selection(self):
        if not hasattr(self, 'pause'):
            return
        self.update_transfer()
        keys = self.keys()
        selected = keys[0] if len(keys) == 1 else None
        for move, widget in self.moves.items():
            self.enable(widget, '' if self.workflow._reordered(keys, move) else tr('请选择可调整顺序的等待或暂停任务。'),
                        tr('只调整待下载任务，不中断当前视频。'))
        finished = self.workflow.completed_keys()
        self.enable(self.clear_completed, self.removable(finished) if finished else tr('没有已完成的任务。'),
                    tr('只移除已完成的队列记录，保留本地文件和下载历史。'))
        self.enable(self.remove_button, self.removable(keys))
        record = self.selected_record()
        files, directory = location(record)
        self.enable(self.open_button, '' if files else tr('没有可打开的已下载视频。'))
        self.enable(self.locate_button, '' if directory and Path(directory).is_dir() else tr('文件目录尚不可用。'))
        self.enable(self.retry_button, self.workflow.retry_download_reason(selected))
        category = self.state_filter.currentData()
        filtered = isinstance(category, str)
        failed = len(self.workflow.failed_downloads(category if filtered else None))
        self.retry_all_button.setText(tr('重试此类失败项') if filtered else tr('重试全部失败项'))
        reason = (tr('当前没有下载失败的任务。') if not failed else
                  tr('请先结束当前操作，或继续已暂停的下载。') if not self.workflow.can_start else '')
        self.enable(self.retry_all_button, reason, format_count('按原画质和保存位置重试 {0} 个失败任务。', failed))
        pending = set(self.workflow.pending_quality())
        chosen = pending.intersection(keys)
        for widget in (self.accept_quality, self.skip_quality):
            widget.setVisible(bool(pending))
            self.enable(widget, tr('请选择待确认画质的任务。') if not chosen else
                        tr('请等待本批任务结束。') if not self.workflow.can_start else '',
                        format_count('只处理所选的 {0} 个待确认任务。', len(chosen)))
        self.enable(self.redownload_button, tr('请先确认画质或跳过。') if chosen else
                    self.workflow.download_disabled_reason([selected] if selected else [], selection=True, force=True))
        result = record.get('download_result') or {}
        category = tr(FAILURES[failure_kind(result)]) if record.get('state') == 'failed' else ''
        cover = {'saved': tr('已保存同名 JPG 封面'), 'exists': tr('已保留同名文件'),
                 'failed': tr('视频已保存，封面保存失败。'), 'unavailable': tr('视频已保存，站点未提供封面。')}
        parts = (category, result.get('error'), result.get('hint'), cover.get(result.get('cover_status')),
                 directory or record.get('target_root'))
        self.result.setText('\n'.join(dict.fromkeys(str(part) for part in parts if part)))
        self.result.setVisible(bool(self.result.text()))

    def menu_commands(self):
        return [(widget.text(), widget.click, '' if widget.isEnabled() else widget.toolTip())
                for widget in (self.pause, self.stop, *self.moves.values(), self.open_button, self.locate_button,
                               self.accept_quality, self.skip_quality, self.retry_button, self.retry_all_button,
                               self.redownload_button, self.remove_button) if not widget.isHidden()]
