import os
import shutil
import subprocess
import sys

sys.path.insert(0, "/home/ubuntu/dashboard-batch")
import sync

src_root = "/home/ubuntu/dashboard-batch"
staging = "/home/ubuntu/dashboard-batch/.publish"
dst_root = "/var/www/etf-dashboard"

if os.path.exists(staging):
    shutil.rmtree(staging)
os.makedirs(staging)

files = sync.collect_files()
for rel in files:
    src = os.path.join(src_root, rel)
    dst = os.path.join(staging, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)

# 웹 루트가 ubuntu 소유이므로 sudo 없이 rsync (cron 환경에서도 확실히 동작).
subprocess.run(["/usr/bin/rsync", "-a", "--delete", staging + "/", dst_root + "/"], check=True)
print(f"published {len(files)} files")