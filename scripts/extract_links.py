# -*- coding: utf-8 -*-
"""从 问题单号.xlsx 的超链接中解析问题单号 -> UUID 映射，保存为 问题单_uuid_map.json。

   目录约定（见 操作手册.md）：
     项目根/
       ├─ 问题单号/问题单号.xlsx      （只读数据源）
       ├─ scripts/                      （本脚本所在）
       └─ workdata/问题单_uuid_map.json （输出映射）
   脚本位于 scripts/ 下，项目根 = 本脚本所在目录的上一级。
"""
import os, zipfile, re, json, io, sys
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
XLSX = os.path.join(ROOT, '问题单号', '问题单号.xlsx')
OUTPATH = os.path.join(ROOT, 'workdata', '问题单_uuid_map.json')

z = zipfile.ZipFile(XLSX)
rels = z.read('xl/worksheets/_rels/sheet1.xml.rels').decode('utf-8')
mp = {}
pat = re.compile(r'Target="http://idms\.h3c\.com/Login\?tabUrl=DefectDetail/Default/([0-9a-fA-F-]+)\$tabTitle=(\d+)"')
for m in pat.finditer(rels):
    mp[m.group(2)] = m.group(1)
out = {k: mp[k] for k in sorted(mp, key=int)}
os.makedirs(os.path.dirname(OUTPATH), exist_ok=True)
with open(OUTPATH, 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print('total links:', len(mp))
print('saved:', OUTPATH)