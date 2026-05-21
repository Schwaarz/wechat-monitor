"""
wechat_checker.py - Android 微信 UI 自动化核心模块

流程：
  唤醒屏幕 → 启动微信 → 进入文件传输助手 → 发送 URL → 点击链接卡片
  → 等待 WebView 加载 → 截图 + 提取 UI 文本 → 返回主界面 + 删除消息
"""
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class CheckResult:
    url_id: str
    url: str
    device_name: str
    screenshot_path: Optional[str]
    webview_loaded: bool
    ui_texts: list = field(default_factory=list)
    error: Optional[str] = None


# WeChat UI 选择器集中管理（微信版本更新时只改此处）
class _Sel:
    # 微信首页底部搜索按钮（放大镜图标）
    SEARCH_BTN = {'resourceId': 'com.tencent.mm:id/f8s'}
    # 搜索输入框
    SEARCH_INPUT = {'resourceId': 'com.tencent.mm:id/bhn'}
    # 聊天输入框
    CHAT_INPUT = {'resourceId': 'com.tencent.mm:id/bkk'}
    # 发送按钮
    SEND_BTN = {'text': '发送'}
    # 微信主界面底部"微信"标签（用于判断是否在主页）
    MAIN_TAB = {'text': '微信', 'resourceId': 'com.tencent.mm:id/dn1'}
    # WebView URL 栏（判断是否进入了 WebView）
    WEBVIEW_URLBAR = {'resourceId': 'com.tencent.mm:id/an2'}
    # WebView 返回按钮
    WEBVIEW_BACK = {'resourceId': 'com.tencent.mm:id/an1'}


class WeChatChecker:
    WECHAT_PACKAGE = 'com.tencent.mm'
    WECHAT_ACTIVITY = 'com.tencent.mm/.ui.LauncherUI'
    # 直接打开 WebView 的 Activity（部分版本有效，作为快速路径尝试）
    WEBVIEW_ACTIVITY = 'com.tencent.mm/.plugin.webview.ui.tools.WebViewUI'

    def __init__(self, serial: str, device_name: str, wechat_config: dict, screenshot_dir: str):
        self.serial = serial
        self.device_name = device_name
        self.cfg = wechat_config
        self.screenshot_dir = screenshot_dir
        self._d = None  # uiautomator2 Device 实例

    # ------------------------------------------------------------------ #
    #  设备连接管理                                                        #
    # ------------------------------------------------------------------ #

    def connect(self) -> bool:
        """连接设备，初始化 uiautomator2。"""
        try:
            import uiautomator2 as u2
            self._d = u2.connect(self.serial)
            info = self._d.info
            logger.info(
                f"[{self.device_name}] 已连接: "
                f"{info.get('productName', '')} Android {info.get('sdkInt', '')}"
            )
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] 连接失败: {e}")
            self._d = None
            return False

    def is_connected(self) -> bool:
        if self._d is None:
            return False
        try:
            self._d.info
            return True
        except Exception:
            return False

    def reconnect(self) -> bool:
        """断线重连（重启 uiautomator2 服务后重试）。"""
        logger.info(f"[{self.device_name}] 尝试重连...")
        try:
            if self._d:
                self._d.service('uiautomator').restart()
                time.sleep(2)
            return self.connect()
        except Exception as e:
            logger.error(f"[{self.device_name}] 重连失败: {e}")
            return False

    # ------------------------------------------------------------------ #
    #  屏幕管理                                                            #
    # ------------------------------------------------------------------ #

    def ensure_screen_on(self) -> None:
        """确保屏幕亮起，无密码锁屏时自动解锁。"""
        if not self._d.info.get('screenOn', True):
            self._d.press('power')
            time.sleep(1)
        # 检查是否在锁屏界面
        if self._is_locked():
            logger.info(f"[{self.device_name}] 检测到锁屏，尝试上滑解锁")
            w, h = self._d.window_size()
            self._d.swipe(w // 2, int(h * 0.8), w // 2, int(h * 0.2), duration=0.3)
            time.sleep(0.5)
            if self._is_locked():
                logger.warning(f"[{self.device_name}] 锁屏无法自动解锁（可能有密码），请手动解锁")

    def _is_locked(self) -> bool:
        try:
            return self._d.info.get('screenOn', True) and \
                   'keyguard' in (self._d.app_current().get('package', '') or '').lower()
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    #  主检测流程                                                          #
    # ------------------------------------------------------------------ #

    def run_check(self, url_id: str, url: str) -> CheckResult:
        """
        执行一次完整的链接检测。返回 CheckResult，无论成功与否。
        """
        screenshot_path = None
        try:
            self.ensure_screen_on()

            # 先尝试快速路径（adb intent 直接打开 WebView）
            webview_loaded = self._try_open_via_intent(url)

            if not webview_loaded:
                # 降级：通过文件传输助手发送链接
                if not self._launch_wechat():
                    return CheckResult(
                        url_id=url_id, url=url,
                        device_name=self.device_name,
                        screenshot_path=None,
                        webview_loaded=False,
                        error='微信启动失败',
                    )
                if not self._navigate_to_file_transfer_helper():
                    self._go_back_to_main()
                    return CheckResult(
                        url_id=url_id, url=url,
                        device_name=self.device_name,
                        screenshot_path=None,
                        webview_loaded=False,
                        error='无法进入文件传输助手',
                    )
                if not self._send_url_message(url):
                    self._go_back_to_main()
                    return CheckResult(
                        url_id=url_id, url=url,
                        device_name=self.device_name,
                        screenshot_path=None,
                        webview_loaded=False,
                        error='发送链接失败',
                    )
                webview_loaded = self._tap_sent_link_and_wait()

            # 截图
            screenshot_path = self._take_screenshot(url_id)
            # 提取 UI 文本
            ui_texts = self._collect_ui_texts()

            return CheckResult(
                url_id=url_id,
                url=url,
                device_name=self.device_name,
                screenshot_path=screenshot_path,
                webview_loaded=webview_loaded,
                ui_texts=ui_texts,
            )

        except Exception as e:
            logger.exception(f"[{self.device_name}] 检测异常: {e}")
            return CheckResult(
                url_id=url_id, url=url,
                device_name=self.device_name,
                screenshot_path=screenshot_path,
                webview_loaded=False,
                error=str(e),
            )
        finally:
            # 无论如何都尝试清理并返回主界面
            try:
                self._cleanup_and_go_back()
            except Exception:
                pass

    # ------------------------------------------------------------------ #
    #  快速路径：adb intent 打开 WebView                                   #
    # ------------------------------------------------------------------ #

    def _try_open_via_intent(self, url: str) -> bool:
        """
        尝试通过 adb intent 直接打开微信 WebView。
        成功打开返回 True，失败（WebView 未出现）返回 False。
        """
        try:
            import subprocess
            cmd = [
                'adb', '-s', self.serial,
                'shell', 'am', 'start',
                '-n', self.WEBVIEW_ACTIVITY,
                '--es', 'url', url,
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if result.returncode != 0 or 'Error' in result.stdout:
                logger.debug(f"[{self.device_name}] intent 方式失败: {result.stdout.strip()}")
                return False

            time.sleep(self.cfg.get('launch_wait_seconds', 3))
            # 验证 WebView 是否真正打开（检查当前 app 和包名）
            current = self._d.app_current()
            if current.get('package') == self.WECHAT_PACKAGE:
                logger.debug(f"[{self.device_name}] intent 方式成功打开 WebView")
                time.sleep(self.cfg.get('webview_load_wait_seconds', 3))
                return True
            return False
        except Exception as e:
            logger.debug(f"[{self.device_name}] intent 方式异常: {e}")
            return False

    # ------------------------------------------------------------------ #
    #  文件传输助手流程                                                    #
    # ------------------------------------------------------------------ #

    def _launch_wechat(self) -> bool:
        """启动微信，等待主界面出现。"""
        self._d.app_start(self.WECHAT_PACKAGE, stop=False)
        time.sleep(self.cfg.get('launch_wait_seconds', 3))
        current = self._d.app_current()
        if current.get('package') != self.WECHAT_PACKAGE:
            logger.warning(f"[{self.device_name}] 微信启动后前台不是微信: {current}")
            return False
        return True

    def _navigate_to_file_transfer_helper(self) -> bool:
        """通过搜索进入文件传输助手聊天页。"""
        keyword = self.cfg.get('file_transfer_helper_keyword', '文件传输助手')

        # 点击搜索图标
        try:
            self._d(resourceId='com.tencent.mm:id/f8s').click(timeout=3)
        except Exception:
            # 尝试点击顶部搜索框区域
            try:
                self._d(text='搜索').click(timeout=2)
            except Exception:
                logger.warning(f"[{self.device_name}] 未找到搜索按钮")
                return False

        time.sleep(0.5)

        # 输入搜索关键词
        try:
            search_input = self._d(focused=True)
            if not search_input.exists:
                search_input = self._d(className='android.widget.EditText')
            search_input.set_text(keyword)
        except Exception as e:
            logger.warning(f"[{self.device_name}] 搜索输入失败: {e}")
            return False

        time.sleep(1)

        # 点击搜索结果中的"文件传输助手"
        try:
            self._d(text=keyword).click(timeout=5)
            time.sleep(1)
            return True
        except Exception:
            # 备用：点击第一个搜索结果
            try:
                self._d(resourceId='com.tencent.mm:id/b1p').click(timeout=3)
                time.sleep(1)
                return True
            except Exception as e:
                logger.warning(f"[{self.device_name}] 点击文件传输助手失败: {e}")
                return False

    def _send_url_message(self, url: str) -> bool:
        """在聊天输入框输入 URL 并发送。"""
        try:
            # 找到聊天输入框
            chat_input = self._d(resourceId='com.tencent.mm:id/bkk')
            if not chat_input.exists(timeout=3):
                # 备用：任意可编辑区域
                chat_input = self._d(className='android.widget.EditText')
            chat_input.click()
            time.sleep(0.3)
            chat_input.clear_text()
            chat_input.set_text(url)
            time.sleep(0.3)

            # 点击发送按钮
            send_btn = self._d(text='发送')
            if not send_btn.exists(timeout=2):
                # 部分版本用资源 id
                send_btn = self._d(resourceId='com.tencent.mm:id/b7w')
            send_btn.click()
            time.sleep(0.5)
            return True
        except Exception as e:
            logger.warning(f"[{self.device_name}] 发送消息失败: {e}")
            return False

    def _tap_sent_link_and_wait(self) -> bool:
        """点击刚发送的链接卡片，等待 WebView 加载。"""
        timeout = self.cfg.get('page_load_timeout_seconds', 10)
        wait_after = self.cfg.get('webview_load_wait_seconds', 3)

        try:
            # 查找链接卡片：微信对 URL 会生成预览卡片
            # 通过匹配 URL 文本或链接卡片资源 ID
            link = self._d(textContains='http', instance=0)
            if not link.exists(timeout=3):
                # 有时显示为链接标题，尝试点击最新消息气泡
                link = self._d(resourceId='com.tencent.mm:id/b2c', instance=0)
            link.click()
        except Exception as e:
            logger.warning(f"[{self.device_name}] 点击链接卡片失败: {e}")
            return False

        # 等待 WebView 加载
        deadline = time.time() + timeout
        while time.time() < deadline:
            current = self._d.app_current()
            if current.get('package') == self.WECHAT_PACKAGE:
                # 检查是否有 WebView 相关 activity
                activity = current.get('activity', '')
                if 'webview' in activity.lower() or 'browser' in activity.lower():
                    time.sleep(wait_after)
                    logger.debug(f"[{self.device_name}] WebView 已加载")
                    return True
            time.sleep(0.5)

        # 超时后仍然认为部分加载，继续截图检测
        logger.warning(f"[{self.device_name}] WebView 加载超时（{timeout}s），继续检测")
        return False

    # ------------------------------------------------------------------ #
    #  截图与 UI 文本提取                                                  #
    # ------------------------------------------------------------------ #

    def _take_screenshot(self, url_id: str) -> Optional[str]:
        """截图并保存。"""
        os.makedirs(self.screenshot_dir, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
        filename = f"{url_id}_{self.device_name}_{ts}.png"
        path = os.path.join(self.screenshot_dir, filename)
        try:
            self._d.screenshot(path)
            logger.debug(f"[{self.device_name}] 截图保存: {path}")
            return path
        except Exception as e:
            logger.warning(f"[{self.device_name}] 截图失败: {e}")
            return None

    def _collect_ui_texts(self) -> list:
        """提取当前屏幕所有可见文本节点。"""
        texts = []
        try:
            xml = self._d.dump_hierarchy()
            # 简单正则提取 text 属性值
            import re
            matches = re.findall(r'text="([^"]+)"', xml)
            texts = [m for m in matches if m.strip()]
            logger.debug(f"[{self.device_name}] 提取 {len(texts)} 个文本节点")
        except Exception as e:
            logger.warning(f"[{self.device_name}] UI 文本提取失败: {e}")
        return texts

    # ------------------------------------------------------------------ #
    #  清理                                                                #
    # ------------------------------------------------------------------ #

    def _cleanup_and_go_back(self) -> None:
        """尝试删除发送的消息，并返回微信主界面。"""
        try:
            self._delete_last_sent_message()
        except Exception:
            pass
        self._go_back_to_main()

    def _delete_last_sent_message(self) -> None:
        """长按最后发送的消息 → 删除，防止文件传输助手消息堆积。"""
        try:
            # 回到聊天页面（如果在 WebView 中先返回）
            for _ in range(3):
                current = self._d.app_current()
                activity = current.get('activity', '')
                if 'webview' in activity.lower():
                    self._d.press('back')
                    time.sleep(0.5)
                else:
                    break

            # 长按最近的消息气泡
            msg = self._d(resourceId='com.tencent.mm:id/b2c', instance=0)
            if not msg.exists(timeout=2):
                return
            msg.long_click()
            time.sleep(0.5)

            # 点击"删除"菜单项
            delete_btn = self._d(text='删除')
            if delete_btn.exists(timeout=2):
                delete_btn.click()
                time.sleep(0.3)
                # 确认删除弹窗
                confirm = self._d(text='删除')
                if confirm.exists(timeout=1):
                    confirm.click()
        except Exception as e:
            logger.debug(f"[{self.device_name}] 删除消息失败（可忽略）: {e}")

    def _go_back_to_main(self) -> None:
        """多次按返回键，直到回到微信主界面。"""
        for _ in range(5):
            try:
                current = self._d.app_current()
                if current.get('package') != self.WECHAT_PACKAGE:
                    self._d.app_start(self.WECHAT_PACKAGE)
                    time.sleep(1)
                    return
                activity = current.get('activity', '')
                if 'LauncherUI' in activity:
                    return
                self._d.press('back')
                time.sleep(0.4)
            except Exception:
                break
