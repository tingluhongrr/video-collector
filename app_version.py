"""应用版本；窗口和 Windows 发行文件共用此处的版本号。"""

APP_NAME = '视频采集器'
APP_VERSION = '1.4.3'
EXE_NAME = f'VideoCollector-v{APP_VERSION}'
WINDOWS_VERSION = (*map(int, APP_VERSION.split('.')), 0)
