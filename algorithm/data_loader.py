"""旧实验入口的数据加载兼容层。

新代码应直接调用 ``product_data.load_product`` 获取带名称的统一数据模型。旧的
``main.py`` 仍使用位置参数，因此这里保留 ``load_data`` 和维修时间解析别名。
"""

from product_data import load_product, periods, scheduler_args


# 保留旧名称，避免已有实验代码的导入语句失效。
parse_unavailable_periods = periods


def load_data(excel_path):
    """读取工作簿，并转换成旧调度函数使用的位置参数元组。"""
    product_data = load_product(excel_path)
    return scheduler_args(product_data)
