"""
state_manager.py - 链接状态持久化与告警决策
"""
import json
import os
import logging
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)


class LinkStatus(Enum):
    UNKNOWN = "unknown"
    NORMAL = "normal"
    ANOMALY = "anomaly"
    UNREACHABLE = "unreachable"  # 设备离线，无法检测


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def _from_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    return datetime.fromisoformat(s)


@dataclass
class LinkState:
    url_id: str
    url: str
    current_status: LinkStatus = LinkStatus.UNKNOWN
    last_checked: Optional[datetime] = None
    last_status_change: Optional[datetime] = None
    # 连续异常次数（用于 threshold 判断）
    consecutive_anomaly_count: int = 0
    # 连续正常次数
    consecutive_normal_count: int = 0
    # 上次发送告警的时间
    last_alert_sent: Optional[datetime] = None
    # 上次发送恢复通知的时间
    last_recovery_sent: Optional[datetime] = None
    # 本次异常匹配到的关键词
    matched_keywords: list = field(default_factory=list)
    # 异常首次发现时间（用于计算持续时长）
    anomaly_first_detected: Optional[datetime] = None

    def to_dict(self) -> dict:
        return {
            'url_id': self.url_id,
            'url': self.url,
            'current_status': self.current_status.value,
            'last_checked': _to_iso(self.last_checked),
            'last_status_change': _to_iso(self.last_status_change),
            'consecutive_anomaly_count': self.consecutive_anomaly_count,
            'consecutive_normal_count': self.consecutive_normal_count,
            'last_alert_sent': _to_iso(self.last_alert_sent),
            'last_recovery_sent': _to_iso(self.last_recovery_sent),
            'matched_keywords': self.matched_keywords,
            'anomaly_first_detected': _to_iso(self.anomaly_first_detected),
        }

    @classmethod
    def from_dict(cls, d: dict) -> 'LinkState':
        return cls(
            url_id=d['url_id'],
            url=d['url'],
            current_status=LinkStatus(d.get('current_status', 'unknown')),
            last_checked=_from_iso(d.get('last_checked')),
            last_status_change=_from_iso(d.get('last_status_change')),
            consecutive_anomaly_count=d.get('consecutive_anomaly_count', 0),
            consecutive_normal_count=d.get('consecutive_normal_count', 0),
            last_alert_sent=_from_iso(d.get('last_alert_sent')),
            last_recovery_sent=_from_iso(d.get('last_recovery_sent')),
            matched_keywords=d.get('matched_keywords', []),
            anomaly_first_detected=_from_iso(d.get('anomaly_first_detected')),
        )


class StateManager:
    def __init__(self, state_file: str = 'state.json'):
        self.state_file = state_file
        self._states: dict[str, LinkState] = {}
        self.load()

    def load(self) -> None:
        """从 JSON 文件加载持久化状态。"""
        if not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            for url_id, d in data.items():
                self._states[url_id] = LinkState.from_dict(d)
            logger.debug(f"已加载 {len(self._states)} 条状态记录")
        except Exception as e:
            logger.warning(f"加载状态文件失败，使用空状态: {e}")

    def save(self) -> None:
        """原子写入状态到 JSON 文件（先写临时文件再重命名）。"""
        tmp_file = self.state_file + '.tmp'
        try:
            data = {uid: state.to_dict() for uid, state in self._states.items()}
            with open(tmp_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp_file, self.state_file)
        except Exception as e:
            logger.error(f"保存状态文件失败: {e}")
            if os.path.exists(tmp_file):
                os.remove(tmp_file)

    def get_state(self, url_id: str, url: str = '') -> LinkState:
        """获取指定 url_id 的状态，不存在时创建默认状态。"""
        if url_id not in self._states:
            self._states[url_id] = LinkState(url_id=url_id, url=url)
        return self._states[url_id]

    def update_status(
        self,
        url_id: str,
        url: str,
        new_status: LinkStatus,
        matched_keywords: Optional[list] = None,
        consecutive_threshold: int = 2,
    ) -> tuple[bool, bool]:
        """
        更新链接状态，返回 (anomaly_triggered, recovery_triggered)。

        anomaly_triggered=True: 状态切换到 ANOMALY 且满足连续阈值，应发告警
        recovery_triggered=True: 从 ANOMALY 恢复到 NORMAL，应发恢复通知

        注意：UNREACHABLE 不改变 URL 状态，由调用方单独处理设备告警。
        """
        state = self.get_state(url_id, url)
        state.last_checked = _now()
        matched_keywords = matched_keywords or []

        anomaly_triggered = False
        recovery_triggered = False

        if new_status == LinkStatus.UNREACHABLE:
            # 设备不可用时不改变 URL 状态，仅记录检测时间
            self.save()
            return False, False

        if new_status == LinkStatus.ANOMALY:
            state.consecutive_anomaly_count += 1
            state.consecutive_normal_count = 0
            state.matched_keywords = matched_keywords

            if state.anomaly_first_detected is None:
                state.anomaly_first_detected = _now()

            # 满足连续阈值，且之前不是 ANOMALY 状态 → 触发告警
            if (state.consecutive_anomaly_count >= consecutive_threshold
                    and state.current_status != LinkStatus.ANOMALY):
                state.current_status = LinkStatus.ANOMALY
                state.last_status_change = _now()
                anomaly_triggered = True
                logger.info(f"[{url_id}] 状态变更: -> ANOMALY (匹配: {matched_keywords})")

            elif state.current_status != LinkStatus.ANOMALY:
                # 还未达到阈值，更新计数但不改状态
                logger.debug(
                    f"[{url_id}] 异常计数 {state.consecutive_anomaly_count}/{consecutive_threshold}"
                )

        elif new_status == LinkStatus.NORMAL:
            state.consecutive_normal_count += 1
            state.consecutive_anomaly_count = 0
            state.matched_keywords = []

            prev_status = state.current_status
            state.current_status = LinkStatus.NORMAL

            if prev_status == LinkStatus.ANOMALY:
                state.last_status_change = _now()
                recovery_triggered = True
                logger.info(f"[{url_id}] 状态变更: ANOMALY -> NORMAL")
            elif prev_status == LinkStatus.UNKNOWN:
                state.last_status_change = _now()
                logger.info(f"[{url_id}] 状态变更: UNKNOWN -> NORMAL")

            # 恢复后清除异常首次发现时间
            if recovery_triggered:
                state.anomaly_first_detected = None

        self.save()
        return anomaly_triggered, recovery_triggered

    def mark_alert_sent(self, url_id: str) -> None:
        """记录告警发送时间。"""
        state = self.get_state(url_id)
        state.last_alert_sent = _now()
        self.save()

    def mark_recovery_sent(self, url_id: str) -> None:
        """记录恢复通知发送时间。"""
        state = self.get_state(url_id)
        state.last_recovery_sent = _now()
        state.anomaly_first_detected = None
        self.save()

    def should_resend_alert(self, url_id: str, resend_interval_hours: float = 2) -> bool:
        """
        持续异常时，判断是否需要重发告警邮件。
        条件：当前为 ANOMALY 且距上次发告警超过 resend_interval_hours。
        """
        state = self.get_state(url_id)
        if state.current_status != LinkStatus.ANOMALY:
            return False
        if state.last_alert_sent is None:
            return False
        elapsed = (_now() - state.last_alert_sent).total_seconds() / 3600
        return elapsed >= resend_interval_hours

    def get_anomaly_duration(self, url_id: str) -> str:
        """返回异常持续时长的可读字符串，如 '2h 15m'。"""
        state = self.get_state(url_id)
        if not state.anomaly_first_detected:
            return '未知'
        delta = _now() - state.anomaly_first_detected
        total_seconds = int(delta.total_seconds())
        hours, remainder = divmod(total_seconds, 3600)
        minutes = remainder // 60
        if hours > 0:
            return f"{hours}h {minutes}m"
        return f"{minutes}m"
