"""Windows 文件被短暂读取/扫描时，有界重试原子替换。"""
import os
import time


def replace(source, target):
    for attempt in range(6):
        try:
            os.replace(source, target)
            return
        except PermissionError as error:
            if getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == 5:
                raise
            time.sleep(.05 * (attempt+1))
