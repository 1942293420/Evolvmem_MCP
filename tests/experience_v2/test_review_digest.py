"""Unit tests for daily review-inbox Feishu digest formatting."""
from __future__ import annotations

from evolvmem.experience_v2.review_digest import build_text


def test_build_text_empty_link_and_hold_label_mapping() -> None:
    data = {
        "total": 5,
        "new_24h": 2,
        "by_category": {"系统环境经验": 3, "业务经验": 2},
        "items": [
            {"uid": "p1", "category": "系统环境经验", "problem": "低置信候选", "confidence": 0.82, "hold_reason": "low_confidence"},
            {"uid": "p2", "category": "业务经验", "problem": "置顶候选", "confidence": 0.95, "hold_reason": "protected"},
            {"uid": "p3", "category": "前端经验", "problem": "需复核候选", "confidence": 0.91, "hold_reason": "needs_check"},
            {"uid": "p4", "category": "数据经验", "problem": "异常判定候选", "confidence": 0.50, "hold_reason": "invalid_judgment"},
            {"uid": "p5", "category": "系统环境经验", "problem": "无标记候选", "confidence": None, "hold_reason": None},
        ],
    }
    text = build_text(data, link=None, today="2026-12-08")
    assert "📋 EvolvMem 待审经验日报（2026-12-08）" in text
    assert "待审 5 条（近 24 小时新增 2 条）｜系统环境经验 3、业务经验 2" in text
    assert "1. [系统环境经验｜置信 0.82｜置信不足] 低置信候选" in text
    assert "2. [业务经验｜置信 0.95｜重要/置顶] 置顶候选" in text
    assert "3. [前端经验｜置信 0.91｜需复核] 需复核候选" in text
    assert "4. [数据经验｜置信 0.50｜判定异常] 异常判定候选" in text
    assert "5. [系统环境经验｜置信 --｜待审] 无标记候选" in text
    assert "…另有" not in text
    assert "一键处理：控制台 → 审阅箱（可全选后批量通过/拒绝）" in text


def test_build_text_more_than_ten_items_and_link() -> None:
    items = [
        {"uid": f"p{i}", "category": "系统环境经验", "problem": f"问题 {i}", "confidence": 0.80, "hold_reason": "low_confidence"}
        for i in range(1, 13)
    ]
    data = {
        "total": 14,
        "new_24h": 4,
        "by_category": {"系统环境经验": 14},
        "items": items,
    }
    text = build_text(data, link="http://192.168.1.135/#review-inbox", today="2026-12-08")
    assert "10. [系统环境经验｜置信 0.80｜置信不足] 问题 10" in text
    assert "11. " not in text
    assert "…另有 4 条" in text
    assert "一键处理：http://192.168.1.135/#review-inbox（可全选后批量通过/拒绝）" in text
