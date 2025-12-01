import os
import json
import shutil
import subprocess
import re
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import time

# ================= ⚡ 配置区域 =================
SOURCE_DIR = r"D:\Google"  # 源目录
TARGET_DIR = r"D:\GooglePhoto"  # 目标目录
EXIFTOOL_PATH = "exiftool.exe"  # ExifTool 路径

# 并发线程数
MAX_WORKERS = 30
# ==============================================

# 支持的文件扩展名
SUPPORTED_EXTS = {'.jpg', '.jpeg', '.png', '.heic', '.webp', '.gif',
                  '.mp4', '.mov', '.m4v', '.kv', '.avi', '.3gp', '.mkv', '.bmp', '.tiff'}

# 全局统计
count_lock = threading.Lock()
stats = {
    'json_success': 0,  # 用JSON成功修复
    'exif_fallback': 0,  # 无JSON，用自带Exif归档
    'fail': 0  # 彻底失败
}
total_start_time = time.time()


def get_date_from_json(json_path):
    """从 JSON 获取时间"""
    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            timestamp = int(data['photoTakenTime']['timestamp'])
            return datetime.fromtimestamp(timestamp)
    except Exception:
        return None


def get_date_from_file_exif(file_path):
    """
    【保底策略】直接读取文件内部的 Exif 时间
    如果文件里没有 Exif，就返回文件的修改时间
    """
    # 尝试用 ExifTool 读取 CreateDate
    cmd = [EXIFTOOL_PATH, "-T", "-CreateDate", "-d", "%Y:%m:%d %H:%M:%S", file_path]
    try:
        # ExifTool 输出格式: 2023:01:01 12:00:00
        result = subprocess.run(cmd, capture_output=True, text=True)
        date_str = result.stdout.strip()

        # 检查是否获取到了有效时间 (排除 "-" 或空)
        if date_str and ":" in date_str:
            return datetime.strptime(date_str, "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass

    # 如果 ExifTool 读不到，使用文件系统的“修改时间”
    try:
        timestamp = os.path.getmtime(file_path)
        return datetime.fromtimestamp(timestamp)
    except:
        return datetime.now()  # 最后的最后，只能用现在时间


def process_single_file(file_path, json_path):
    """处理单个文件：有JSON就改，没JSON就直接归档"""

    date_obj = None
    used_method = "fail"

    # 1. 尝试从 JSON 获取时间
    if json_path:
        date_obj = get_date_from_json(json_path)
        if date_obj:
            # 有 JSON，执行“写入时间 + 移动”
            date_str = date_obj.strftime("%Y:%m:%d %H:%M:%S")
            cmd = [
                EXIFTOOL_PATH, "-m", "-overwrite_original", "-q",
                f"-AllDates={date_str}",
                f"-FileModifyDate={date_str}",
                f"-FileCreateDate={date_str}",
                f"-QuickTime:CreationDate={date_str}",
                f"-QuickTime:CreateDate={date_str}",
                file_path
            ]
            try:
                subprocess.run(cmd, capture_output=True, check=True)
                used_method = "json_success"
            except:
                pass  # 写入失败也继续移动，不要卡死

    # 2. 如果 JSON 失败或没有 JSON，执行“保底读取”
    if not date_obj:
        date_obj = get_date_from_file_exif(file_path)
        used_method = "exif_fallback"

    # 3. 移动文件到年份文件夹
    if date_obj:
        year_str = date_obj.strftime("%Y")
        target_folder = os.path.join(TARGET_DIR, year_str)
        os.makedirs(target_folder, exist_ok=True)

        filename = os.path.basename(file_path)
        target_path = os.path.join(target_folder, filename)

        if os.path.exists(target_path):
            name, ext = os.path.splitext(filename)
            target_path = os.path.join(target_folder, f"{name}_{int(time.time() * 1000)}{ext}")

        try:
            shutil.move(file_path, target_path)
            return used_method
        except Exception:
            return "fail"

    return "fail"


def clean_filename(name):
    name = re.sub(r'\(\d+\)', '', name)
    name = re.sub(r'-已编辑', '', name)
    name = re.sub(r'-edited', '', name)
    return name.strip().lower()


def process_directory(root, files, executor):
    # 建立 JSON 索引
    json_exact_map = {}
    json_fuzzy_map = {}

    for f in files:
        if f.lower().endswith('.json'):
            full_path = os.path.join(root, f)
            lower_name = f.lower()
            json_exact_map[lower_name] = full_path
            base_pure = os.path.splitext(os.path.splitext(lower_name)[0])[0]
            clean_key = clean_filename(base_pure)
            if clean_key not in json_fuzzy_map:
                json_fuzzy_map[clean_key] = full_path

    futures = []

    # 遍历所有支持的文件
    for filename in files:
        ext = os.path.splitext(filename)[1].lower()
        if ext not in SUPPORTED_EXTS:
            continue

        file_path = os.path.join(root, filename)

        # 尝试匹配 JSON
        json_path = None
        lower_name = filename.lower()

        # 匹配逻辑 A/B/C
        candidate = lower_name + ".json"
        if candidate in json_exact_map: json_path = json_exact_map[candidate]

        if not json_path:
            base_name = os.path.splitext(lower_name)[0]
            candidate = base_name + ".json"
            if candidate in json_exact_map: json_path = json_exact_map[candidate]

        if not json_path:
            clean_key = clean_filename(os.path.splitext(lower_name)[0])
            if clean_key in json_fuzzy_map: json_path = json_fuzzy_map[clean_key]

        # 【核心修改】无论有没有 JSON，都提交任务！
        futures.append(executor.submit(process_single_file, file_path, json_path))

    return futures


def main():
    if not os.path.exists(TARGET_DIR): os.makedirs(TARGET_DIR)

    print(f"=== 🛡️ 保底模式启动 (强制处理所有文件) ===")
    print(f"源目录: {SOURCE_DIR}")
    print("正在扫描目录...")

    all_futures = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        for root, dirs, files in os.walk(SOURCE_DIR):
            futures = process_directory(root, files, executor)
            all_futures.extend(futures)

        total_tasks = len(all_futures)
        print(f"✅ 扫描完成，共发现 {total_tasks} 个文件，开始处理...")

        completed_count = 0

        for future in as_completed(all_futures):
            result_type = future.result()
            completed_count += 1

            with count_lock:
                if result_type in stats:
                    stats[result_type] += 1

            if completed_count % 100 == 0:
                elapsed = time.time() - total_start_time
                if elapsed > 0:
                    speed = completed_count / elapsed
                    remaining = (total_tasks - completed_count) / speed / 60
                    print(
                        f"\r[{completed_count}/{total_tasks}] JSON修复: {stats['json_success']} | 仅归档: {stats['exif_fallback']} | 速度: {speed:.0f}/s | 剩: {remaining:.1f}分",
                        end="")

    print(f"\n\n=== 🎉 处理完成 ===")
    print(f"JSON完美修复: {stats['json_success']}")
    print(f"无JSON强制归档: {stats['exif_fallback']}")
    print(f"失败: {stats['fail']}")


if __name__ == "__main__":
    main()