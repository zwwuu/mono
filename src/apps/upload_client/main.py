import csv
import hashlib
import hmac
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

import requests


class ApiFileUploadIntegrationTest:
    """
    用于测试 /file/api/upload 接口的完整功能

    使用方法：
    1. 确保fileprocessor服务已启动
    2. 准备测试数据（在test_data目录下）
    3. 运行main方法执行测试
    4. 查看日志文件 logs/api-upload.log 中的测试结果
    """

    def __init__(self, config_path="config.json"):
        self.config_path = Path(config_path)
        with open(self.config_path, encoding="utf-8") as f:
            config = json.load(f)

        # 测试配置
        self.base_url = config["base_url"].rstrip("/")
        self.upload_url = self.base_url + "/file/api/upload"
        # 测试账号
        self.app_id = config["app_id"]
        self.app_secret = config["app_secret"]
        self.team_id = config["team_id"]
        self.overwrite = config["overwrite"]

        # 超时配置（秒）：大文件（百MB级以上）服务端处理耗时较长，原 30s 会触发 read timeout
        # 连接超时保持较短，读超时放宽，整体调用超时由 CALL_TIMEOUT_SECONDS 控制（0 表示不限）
        self.connect_timeout_seconds = config["connect_timeout_seconds"]
        self.read_timeout_seconds = config["read_timeout_seconds"]
        # requests 没有单独的 write/call 超时；(connect, read) 覆盖 Java 的超时设置，
        # call_timeout_seconds 为 0 时不设总超时
        self.write_timeout_seconds = config["write_timeout_seconds"]
        self.call_timeout_seconds = config["call_timeout_seconds"]
        self.timeout = (self.connect_timeout_seconds, self.read_timeout_seconds)

        # 测试数据目录
        self.test_data_dir = Path(config["test_data_dir"])
        # 失败记录CSV文件路径（基础路径）
        self.failed_csv_base_path = config["failed_csv_base_path"]
        # 文件夹上传的基础路径
        self.upload_base_path = config["upload_base_path"]
        # 禁止上传的文件扩展名（与服务端 FileUtils.DISALLOWED_EXTENSIONS 保持一致）
        self.disallowed_extensions = set(config["disallowed_extensions"])

        # 实际使用的CSV文件路径（带时间戳）
        self.failed_csv_path = None
        # 失败记录CSV写入器：每笔失败记录立即写盘并flush，避免进程中断导致记录丢失
        self.failed_csv_writer = None
        self.failed_csv_file = None
        # 失败记录条数
        self.failed_record_count = 0

        # 创建HTTP客户端（大文件上传需放宽超时，详见上方常量说明）
        self.session = requests.Session()

        Path("logs").mkdir(parents=True, exist_ok=True)
        if not logging.getLogger().hasHandlers():
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s %(levelname)s %(name)s - %(message)s",
                handlers=[
                    logging.FileHandler("logs/api-upload.log", encoding="utf-8"),
                    logging.StreamHandler(),
                ],
            )
        self.logger = logging.getLogger("ApiFileUploadIntegrationTest")

    def run(self):
        """主测试方法"""
        # 生成带时间戳的CSV文件路径
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.failed_csv_path = f"{self.failed_csv_base_path}_{timestamp}.csv"

        self.logger.info("========================================")
        self.logger.info("API文件上传集成测试开始")
        self.logger.info("========================================")
        self.logger.info("接口地址: %s", self.upload_url)
        self.logger.info("测试数据目录: %s", self.test_data_dir)
        self.logger.info("失败报告: %s", self.failed_csv_path)
        self.logger.info("========================================")

        try:
            # 初始化失败报告CSV（先写表头，保证中断也有文件）
            self.init_failed_csv()

            # 读取测试数据目录
            if not self.test_data_dir.exists() or not self.test_data_dir.is_dir():
                self.logger.error("测试数据目录不存在: %s", self.test_data_dir)
                return

            self.logger.info("测试数据目录: %s", self.test_data_dir)
            # 执行测试
            success_count, fail_count, skipped_count = self.process_directory(self.test_data_dir, self.upload_base_path)

            # 输出统计信息
            total_files = success_count + fail_count + skipped_count
            self.logger.info("========================================")
            self.logger.info("测试统计")
            self.logger.info("========================================")
            self.logger.info("总文件数: %s", total_files)
            self.logger.info("成功: %s", success_count)
            self.logger.info("失败: %s", fail_count)
            self.logger.info("禁止类型(未上传): %s", skipped_count)
            self.logger.info(
                "成功率: %s",
                f"{success_count / total_files * 100:.2f}%" if total_files > 0 else "0%",
            )
            if self.failed_record_count > 0:
                self.logger.warning(
                    "失败报告: %s，失败及禁止记录数: %s",
                    self.failed_csv_path,
                    self.failed_record_count,
                )
            self.logger.info("========================================")
        except Exception as e:
            self.logger.exception("测试执行失败: %s", e)  # noqa: TRY401
        finally:
            self.close_failed_csv()
            self.session.close()

    def generate_sign(self, params, secret):
        """生成签名"""
        # 1. 过滤空值和 sign 字段
        filtered = {k: v for k, v in params.items() if v is not None and v != "" and k != "sign"}
        # 2. 按字典序排列，拼接成 key=value&key=value
        signing_str = "&".join(f"{k}={filtered[k]}" for k in sorted(filtered))
        # 3. HMAC-SHA256 签名
        return hmac.digest(
            secret.encode("utf-8"),
            signing_str.encode("utf-8"),
            hashlib.sha256,
        ).hex()

    def process_directory(self, dir_path, relative_path):
        """递归处理目录（支持根目录文件和多层文件夹）"""
        success_count = 0
        fail_count = 0
        skipped_count = 0

        for entry in sorted(dir_path.rglob("*")):
            if not entry.is_file():
                continue

            # 拼接完整上传路径（已包含文件名与各级目录名），整体做一次特殊字符过滤
            original_path = self.join_path(relative_path, entry.relative_to(dir_path).as_posix())
            file_path = self.sanitize_path(original_path)
            if original_path != file_path:
                self.logger.warning("上传路径已过滤: %s -> %s", original_path, file_path)

            # multipart 中的文件名取自过滤后的路径末段，与 filePath 保持一致
            upload_file_name = file_path.rsplit("/", 1)[-1]
            # 禁止上传的文件类型：本地拦截，不发起上传，直接记入CSV
            file_extension = self.get_file_extension(file_path)

            if file_extension in self.disallowed_extensions:
                skipped_count += 1
                skip_reason = f"禁止的文件类型: {file_extension}"
                self.logger.warning("跳过上传(禁止类型): %s - %s", file_path, skip_reason)
                self.append_failed_record(
                    file_path,
                    str(entry),
                    entry.stat().st_size,
                    skip_reason,
                    "本地拦截，未发起上传",
                )
                continue

            try:
                # 流式上传：fileSize 直接取文件长度，不将文件内容读入内存
                file_size = entry.stat().st_size
                start_time = time.time()
                self.logger.info(
                    "开始上传: %s (%s)",
                    file_path,
                    self.format_file_size(file_size),
                )

                timestamp_ms = int(time.time() * 1000)
                nonce = f"test-nonce-{timestamp_ms}"

                # 生成签名
                sign_params = {
                    "appId": self.app_id,
                    "timestamp": str(timestamp_ms),
                    "nonce": nonce,
                    "filePath": file_path,
                    "fileSize": str(file_size),
                    "teamId": self.team_id,
                }
                signature = self.generate_sign(sign_params, self.app_secret)

                # 构建文件请求体（以文件流方式发送，避免整文件加载到内存）
                data = {
                    "appId": self.app_id,
                    "timestamp": str(timestamp_ms),
                    "nonce": nonce,
                    "filePath": file_path,
                    "fileSize": str(file_size),
                    "overwrite": str(self.overwrite).lower(),
                    "teamId": self.team_id,
                    "signature": signature,
                }

                # 构建 multipart 请求体
                # 构建 HTTP 请求
                # 发起请求
                with entry.open("rb") as fp:
                    files = {
                        "file": (
                            upload_file_name,
                            fp,
                            "application/octet-stream",
                        )
                    }
                    response = self.session.post(
                        self.upload_url,
                        data=data,
                        files=files,
                        timeout=self.timeout,
                    )

                response_body = response.text or ""
                # 解析响应JSON
                is_success = False
                error_msg = ""
                try:
                    json_response = response.json()
                    code = json_response.get("code")
                    is_success = code == 0
                    if not is_success:
                        error_msg = json_response.get("message") or ""
                except (ValueError, AttributeError) as e:
                    error_msg = f"解析响应失败: {e}"

                elapsed_ms = int((time.time() - start_time) * 1000)
                if is_success:
                    success_count += 1
                    self.logger.info(
                        "上传成功: %s (%s)，耗时 %s ms",
                        file_path,
                        self.format_file_size(file_size),
                        elapsed_ms,
                    )
                else:
                    fail_count += 1
                    full_error_msg = f"HTTP {response.status_code} - {error_msg}"
                    self.logger.error(
                        "上传失败: %s - %s，耗时 %s ms",
                        file_path,
                        full_error_msg,
                        elapsed_ms,
                    )
                    # 立即写入失败记录（本地文件路径使用原始文件路径）
                    self.append_failed_record(
                        file_path,
                        str(entry),
                        file_size,
                        full_error_msg,
                        response_body,
                    )

                # 避免请求过快
                time.sleep(0.1)

            except KeyboardInterrupt:
                fail_count += 1
                self.logger.error("上传被中断: %s", file_path)
                self.append_failed_record(
                    file_path,
                    str(entry),
                    entry.stat().st_size,
                    "中断",
                    "",
                )
                raise
            except Exception as e:
                fail_count += 1
                error_msg = self.describe_exception(e)
                self.logger.error("上传异常: %s - %s", file_path, error_msg, exc_info=e)
                # 立即写入失败记录
                self.append_failed_record(
                    file_path,
                    str(entry),
                    entry.stat().st_size,
                    f"异常: {error_msg}",
                    "",
                )

        return success_count, fail_count, skipped_count

    @staticmethod
    def get_file_extension(file_path):
        """获取文件扩展名（小写，不含点；无扩展名返回空字符串）"""
        if not file_path:
            return ""
        # 用 Path.suffix 取扩展名
        return Path(file_path).suffix[1:].lower()

    @staticmethod
    def describe_exception(e):
        """提取异常描述，兼容 message 为 null 的异常"""
        if e is None:
            return "unknown"
        message = str(e)
        type_name = type(e).__name__
        return type_name if not message else f"{type_name}: {message}"

    @staticmethod
    def join_path(parent_path, child_name):
        """拼接路径，保证相对路径以 "/" 开头且不重复分隔符"""
        return str(Path(parent_path) / Path(child_name))

    def init_failed_csv(self):
        """初始化失败记录CSV文件（写入表头）"""
        csv_file = Path(self.failed_csv_path)
        csv_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Long-lived handle: kept as an attribute and closed in
            # close_failed_csv(), so a context manager is wrong here.
            self.failed_csv_file = open(csv_file, "w", newline="", encoding="utf-8")  # noqa: SIM115
            self.failed_csv_writer = csv.writer(self.failed_csv_file)
            self.failed_csv_writer.writerow(["上传路径", "本地文件路径", "文件大小", "失败原因", "响应内容"])
            self.failed_csv_file.flush()
        except OSError as e:
            self.logger.error("初始化失败报告失败: %s", e, exc_info=e)

    def append_failed_record(self, upload_path, local_path, file_size, reason, response_body):
        """追加一条失败记录并立即flush，避免进程中断导致记录丢失"""
        if self.failed_csv_writer is None:
            self.logger.warning("失败报告未初始化，跳过记录: %s", upload_path)
            return
        try:
            self.failed_csv_writer.writerow(
                [upload_path, local_path, str(file_size), reason or "", response_body or ""]
            )
            self.failed_csv_file.flush()
            self.failed_record_count += 1
        except OSError as e:
            self.logger.error("写入失败报告异常: %s", e, exc_info=e)

    def close_failed_csv(self):
        """关闭失败报告文件"""
        if self.failed_csv_writer is not None:
            try:
                self.failed_csv_file.flush()
                self.failed_csv_file.close()
                self.logger.info(
                    "失败报告已关闭: %s，共记录 %s 条失败信息",
                    self.failed_csv_path,
                    self.failed_record_count,
                )
            except OSError as e:
                self.logger.error("关闭失败报告异常: %s", e, exc_info=e)
            finally:
                self.failed_csv_writer = None
                self.failed_csv_file = None

    @staticmethod
    def format_file_size(size):
        """格式化文件大小"""
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size} B" if unit == "B" else f"{size:.2f} {unit}"
            size /= 1024
        return f"{size:.2f} GB"

    @staticmethod
    def sanitize_path(path):
        """
        过滤文件名/文件路径中的特殊字符
        禁止包含: "..", "%00", "\\x", "&"
        将特殊字符替换为下划线（"/" 分隔符保持不变，因此路径层级结构不受影响）

        @param path 原始文件名或文件路径
        @return 过滤后的文件名或文件路径
        """
        if not path:
            return path
        return re.sub(r"\.\.|%00|\\x|&", "_", path)


if __name__ == "__main__":
    ApiFileUploadIntegrationTest().run()
