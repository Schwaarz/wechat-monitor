"""
config_loader.py - 加载并验证 config.yaml 配置文件
"""
import os
import re
import yaml
from typing import Any


def _resolve_env_vars(value: Any) -> Any:
    """递归替换配置值中的 ${ENV_VAR} 环境变量引用。"""
    if isinstance(value, str):
        pattern = re.compile(r'\$\{([^}]+)\}')
        def replacer(match):
            env_name = match.group(1)
            env_val = os.environ.get(env_name, '')
            if not env_val:
                # 允许空值，由调用方校验
                return ''
            return env_val
        return pattern.sub(replacer, value)
    if isinstance(value, dict):
        return {k: _resolve_env_vars(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env_vars(item) for item in value]
    return value


def _merge_defaults(config: dict) -> dict:
    """填充可选字段的默认值。"""
    config.setdefault('check_interval_seconds', 300)

    wechat = config.setdefault('wechat', {})
    wechat.setdefault('package', 'com.tencent.mm')
    wechat.setdefault('file_transfer_helper_keyword', '文件传输助手')
    wechat.setdefault('webview_load_wait_seconds', 3)
    wechat.setdefault('page_load_timeout_seconds', 10)
    wechat.setdefault('launch_wait_seconds', 3)

    detection = config.setdefault('detection', {})
    detection.setdefault('keywords', [
        '已停止访问该网页', '已被举报', '风险提示',
        '该内容已被投诉', '访问的页面有安全风险',
        '当前访问的网站有安全风险',
    ])
    detection.setdefault('use_ocr', True)
    detection.setdefault('consecutive_anomaly_threshold', 2)
    detection.setdefault('resend_alert_interval_hours', 2)

    email = config.setdefault('email', {})
    email.setdefault('smtp_port', 587)
    email.setdefault('use_tls', True)
    email.setdefault('alert_on_anomaly', True)
    email.setdefault('alert_on_recovery', True)
    email.setdefault('device_offline_threshold', 3)

    screenshot = config.setdefault('screenshot', {})
    screenshot.setdefault('save_dir', 'screenshots')
    screenshot.setdefault('retention_days', 7)
    screenshot.setdefault('anomaly_dir', 'screenshots/anomalies')

    logging_cfg = config.setdefault('logging', {})
    logging_cfg.setdefault('level', 'INFO')
    logging_cfg.setdefault('file', 'logs/monitor.log')
    logging_cfg.setdefault('max_bytes', 10 * 1024 * 1024)
    logging_cfg.setdefault('backup_count', 5)

    return config


def _validate(config: dict) -> None:
    """基础字段校验，缺失时抛出 ValueError。"""
    errors = []

    urls = config.get('urls', [])
    if not urls:
        errors.append("urls 列表不能为空")
    for i, u in enumerate(urls):
        if not u.get('id'):
            errors.append(f"urls[{i}] 缺少 id 字段")
        if not u.get('url'):
            errors.append(f"urls[{i}] 缺少 url 字段")

    devices = config.get('devices', [])
    if not devices:
        errors.append("devices 列表不能为空")
    for i, d in enumerate(devices):
        if not d.get('serial'):
            errors.append(f"devices[{i}] 缺少 serial 字段")

    email = config.get('email', {})
    if not email.get('smtp_host'):
        errors.append("email.smtp_host 不能为空")
    if not email.get('sender'):
        errors.append("email.sender 不能为空")
    if not email.get('recipients'):
        errors.append("email.recipients 不能为空")

    if errors:
        raise ValueError("配置文件校验失败:\n" + "\n".join(f"  - {e}" for e in errors))


def load_config(config_path: str = 'config.yaml') -> dict:
    """
    加载配置文件，解析环境变量，填充默认值，并校验必填项。
    返回完整配置字典。
    """
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"配置文件不存在: {config_path}")

    with open(config_path, 'r', encoding='utf-8') as f:
        raw = yaml.safe_load(f)

    if not isinstance(raw, dict):
        raise ValueError("config.yaml 格式错误，应为 YAML 字典")

    config = _resolve_env_vars(raw)
    config = _merge_defaults(config)

    # 如果 email.password 为空，尝试从环境变量读取
    if not config['email'].get('password'):
        config['email']['password'] = os.environ.get('EMAIL_PASSWORD', '')

    _validate(config)
    return config
