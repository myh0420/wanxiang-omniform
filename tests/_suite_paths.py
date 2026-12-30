"""套件共用的产物目录：统一落仓库内 `.runtime/temp/suite_out`，绝不写用户目录。

1.64 起默认输出目录改成「文档/OmniForm/output」，1.66.3 又改成非系统盘优先。
套件里原先写死 `OUT = ROOT / "data" / "output"`，改完之后产物实际落到用户真实
产物目录（本机是 `E:\\mayuh\\AI\\OmniForm\\output`），而清理和断言还在看老目录：
结果是跑一轮回归就往用户目录里倒几百个测试文件，而且套件因为老目录里的历史残留
（`-1`、`-2` 后缀）报「同名加序号」失败——测试自己把自己搞红了。

所以这里集中给出 `OUT`，并把它写进 `OMNIFORM_OUTPUT`：
`paths.default_output_root()` 与 `bootstrap._configured_output_dir()` 都认这个
环境变量、优先于 `data/config.json` 里的 `output_dir`，于是套件里做的转换
（包括 `build_service()` 真实拉起的服务）全部落在临时目录，套件的清理逻辑也
清得掉。单独跑 `python tests/test_data.py` 与走 `pytest tests/test_suites.py`
行为一致。

要临时指到别处：`set OMNIFORM_OUTPUT=D:\\somewhere\\out`。

并行跑（`pytest tests/test_suites.py -n 4`）时，每个 worker 在 `suite_out/<worker>`
各用一层：套件会自造同名样张（`basic.xlsx`、`green.mp4`、字体子集…），共用一层会
互相删掉对方的输入。
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 并行跑（pytest -n）时每个 worker 各用一个子目录：套件之间会创建同名临时文件
# （图片/字体/PDF 样张），共用一个目录会互相删掉对方的输入。
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "").strip() or "local"
OUT = Path(os.environ.get("OMNIFORM_OUTPUT")
           or ROOT / ".runtime" / "temp" / "suite_out" / WORKER)
OUT.mkdir(parents=True, exist_ok=True)
# 注入给同进程里后面才创建的存储层：配置里的 output_dir 不再压过它。
os.environ["OMNIFORM_OUTPUT"] = str(OUT)
