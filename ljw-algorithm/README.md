# SOT-23-13R 自动排产

在本目录运行，需要 Python 和 `openpyxl`。

```bash
python schedule.py   # 读取同目录的按班产能版 MES，生成 排产结果.xlsx
python check.py      # 校验设备资格、工站顺序、在制占用及 TP 日额度
python visualize.py  # 读取排产结果，生成 设备排程.html
```

先保留在制批次，再沿 DB → WB → MD → TP → CP → TS 派工。同一开工时刻优先安排高优先级批次；普通站按设备和工艺的实际班产能估时，TP 按日累计发出量、按 24 小时估算回厂。

已有排产结果时，只需运行第三条命令。双击 HTML 即可离线查看车流回放：选择批次，沿统一时间轴播放或拖动，观察它依次换到各工站的设备车道。


