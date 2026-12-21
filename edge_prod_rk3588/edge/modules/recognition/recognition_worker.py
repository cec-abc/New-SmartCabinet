"""识别工作线程：调用色环引擎的四键直出入口，产出协议应答并回调。"""
from __future__ import annotations

from collections.abc import Callable
from time import monotonic
from typing import Protocol

from edge.base.base_thread import BaseThread
from edge.exceptions import EdgeError, ErrorCode
from edge.interfaces.i_camera import FrameImage
from edge.interfaces.i_logger import ILogger
from edge.interfaces.i_sinks import AckFrame
from edge.modules.recognition.recognition_utils import AckItem, buildAck

## @file edge/modules/recognition/recognition_worker.py
## @brief 识别工作线程：生产链路只调用色环四键直出入口
## @author 袁燕

## @brief 日志模块名
MODULE_NAME = "RecognitionWorker"
## @brief 秒转毫秒系数
MILLISECONDS_PER_SECOND: int = 1000
## @brief 结果回调类型
ResultCallback = Callable[[int, AckFrame, str], None]
## @brief 失败回调类型
ErrorCallback = Callable[[int, Exception], None]


## @brief 色环引擎四键直出接口；生产Worker只依赖此局部协议，不改L1接口层
class IColorRingDirectEngine(Protocol):
    ## @brief 按worker直接输出四键协议条目
    #  @param image 图像字节
    #  @param workerId 线程编号
    #  @return 协议条目列表
    def recognizeFrameByWorker(self, image: FrameImage,
                               workerId: int) -> list[AckItem]:
        ...


## @brief 识别线程；单轮完成识别到回调后退出，异常只影响本线程
class RecognitionWorker(BaseThread):
    ## @brief 构造识别线程
    #  @param workerId 线程编号
    #  @param requestId 上位机请求标识
    #  @param saveDir 该worker的采集目录（注入）
    #  @param engine 色环直出引擎（注入）
    #  @param logger 可选日志器
    #  @param onResult 结果回调，只做轻量上抛
    #  @param onError 失败回调，只做轻量上抛
    #  @param frames 本轮流式帧
    #  @return 无
    def __init__(self, workerId: int, requestId: str, saveDir: str,
                 engine: IColorRingDirectEngine, logger: ILogger | None,
                 onResult: ResultCallback, onError: ErrorCallback,
                 frames: tuple[bytes, ...] = ()) -> None:
        super().__init__(name=f"RecognitionWorker-{workerId}", logger=logger)
        ## @brief 线程编号
        self._workerId: int = workerId
        ## @brief 上位机请求标识
        self._requestId: str = requestId
        ## @brief 采集目录
        self._saveDir: str = saveDir
        ## @brief 生产识别引擎
        self._engine: IColorRingDirectEngine = engine
        ## @brief 可选日志器
        self._logger: ILogger | None = logger
        ## @brief 结果回调
        self._onResult: ResultCallback = onResult
        ## @brief 失败回调
        self._onError: ErrorCallback = onError
        ## @brief 本轮流式帧
        self._frames: tuple[bytes, ...] = frames

    ## @brief 单轮识别主流程；顶层异常转失败回调，不外抛、不波及其他线程
    #  @return 无
    def runLoop(self) -> None:
        try:
            if not self._frames:
                raise EdgeError(ErrorCode.CAPTURE, "色环识别收到的帧为空")
            startedAt = monotonic()
            items: list[AckItem] = self._engine.recognizeFrameByWorker(
                self._frames[0], self._workerId,
            )
            elapsedMs = (monotonic() - startedAt) * MILLISECONDS_PER_SECOND
            if self._logger is not None:
                self._logger.info(
                    MODULE_NAME,
                    f"worker={self._workerId} 识别线程耗时={elapsedMs:.2f}ms "
                    f"条目={len(items)} req={self._requestId or '-'}",
                )
            self.emitResult(buildAck(self._requestId, items))
        except EdgeError as error:
            self.emitFailure(error)
        except Exception as error:
            self.emitFailure(EdgeError(ErrorCode.INFERENCE_TIMEOUT, f"识别流程异常: {error}"))

    ## @brief 成功回调：只做轻量上抛，禁止在此执行阻塞IO
    #  @param ack 应答帧
    #  @return 无
    def emitResult(self, ack: AckFrame) -> None:
        if self._logger is not None:
            self._logger.info(MODULE_NAME, f"worker-{self._workerId} 识别完成")
        self._onResult(self._workerId, ack, self._requestId)

    ## @brief 失败回调：记录异常码后轻量上抛
    #  @param error 业务异常
    #  @return 无
    def emitFailure(self, error: EdgeError) -> None:
        if self._logger is not None:
            self._logger.error(
                MODULE_NAME,
                f"worker-{self._workerId} 失败 {error.code.name}",
                exception=error,
            )
        self._onError(self._workerId, error)
