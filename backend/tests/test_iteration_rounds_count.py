"""已执行轮数口径守卫：agent_runs.iteration 与轨迹步号同源。

done 事件、挂起落库、恢复起点都必须存「循环索引 + 1」。原实现三处各异
（done 存恢复后相对轮数、挂起存绝对索引），同一条 run 从挂起到完成会在
「迭代 X/max」里跳变，且与轨迹「第 n 步」（iteration + 1）对不上。

运行: python -m pytest backend/tests/test_iteration_rounds_count.py -v
"""
import database as db


def test_index_converts_to_one_based_count():
    assert db.executed_rounds(0) == 1
    assert db.executed_rounds(9) == 10


def test_unexecuted_and_missing_stay_zero():
    # max_iterations=0 / 恢复后未再进循环时索引为 -1；None 是缺省的兜底
    assert db.executed_rounds(-1) == 0
    assert db.executed_rounds(None) == 0
    assert db.executed_rounds("bad") == 0
