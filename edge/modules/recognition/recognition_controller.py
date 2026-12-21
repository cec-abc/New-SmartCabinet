"""识别模块门面：装载色环三表、按worker触发四键直出、回调轻量转接。"""
from __future__ import annotations

from collections import deque
from threading import Lock

from edge.base.base_service import BaseService
from edge.exceptions import EdgeError, ErrorCode
from edge.interfaces.i_logger import ILogger
from edge.interfaces.i_recognition_engine import IRecognitionEngine
from edge.interfaces.i_sinks import AckFrame, IRecognitionSink
from edge.modules.recognition.recognition_worker import RecognitionWorker

## @file edge/modules/recognition/recognition_controller.py
## @brief 识别模块门面：生产只触发色环直出worker
## @author 袁燕

## @brief 日志模块名
MODULE_NAME = "RecognitionController"
## @brief 丢帧日志抽样间隔，每累计到该倍数才记一条日志
DEFAULT_DROPPED_FRAME_LOG_INTERVAL: int = 10
## @brief 每个worker最多排队的帧轮数；避免高频请求无限堆积
MAX_PENDING_FRAMES_PER_WORKER: int = 8


## @brief 识别门面；识别指令唯一下发出口，只依赖 i_sinks.py 回调契约
class RecognitionController(BaseService):
    ## @brief 构造门面
    #  @param engine 色环引擎（注入）
    #  @param saveDirs 每个workerId对应的采集目录
    #  @param sink 识别事件回调
    #  @param logger 可选日志器
    #  @param droppedFrameLogInterval 丢帧日志抽样间隔
    #  @param capabilityAvailable 识别能力是否可用
    #  @return 无
    def __init__(self, engine: IRecognitionEngine,
                 saveDirs: list[str], sink: IRecognitionSink, logger: ILogger | None,
                 droppedFrameLogInterval: int = DEFAULT_DROPPED_FRAME_LOG_INTERVAL,
                 capabilityAvailable: bool = True,
                 queueWhileBusy: bool = False) -> None:
        ## @brief 色环引擎
        self._engine: IRecognitionEngine = engine
        ## @brief 采集目录列表
        self._saveDirs: list[str] = saveDirs
        ## @brief 识别事件回调
        self._sink: IRecognitionSink = sink
        ## @brief 可选日志器
        self._logger: ILogger | None = logger
        ## @brief 是否已初始化
        self._inited: bool = False
        ## @brief 并发触发锁
        self._triggerLock: Lock = Lock()
        ## @brief 当前worker实例，每次触发新建
        self._workers: dict[int, RecognitionWorker] = {}
        ## @brief 因上一轮扫描未结束而丢弃的帧轮数
        self._droppedFrameCount: int = 0
        ## @brief 丢帧日志抽样间隔
        self._droppedFrameLogInterval: int = max(1, droppedFrameLogInterval)
        ## @brief 识别能力是否可用
        self._capabilityAvailable: bool = capabilityAvailable
        ## @brief 是否已停机；停机后不再启动排队识别
        self._stopping: bool = False
        ## @brief worker忙时是否排队；生产开启，兼容旧行为时关闭
        self._queueWhileBusy: bool = queueWhileBusy
        ## @brief 每个worker待处理帧轮队列
        self._pendingFrames: dict[int, deque[tuple[str, tuple[bytes, ...]]]] = {
            index + 1: deque() for index in range(len(saveDirs))
        }

    ## @brief 初始化：校验目录并装载色环三表，只加载一次
    #  @return 无
    #  @raises EdgeError 配置不完整或装载失败时 code=CONFIG
    def init(self) -> None:
        if not self._saveDirs:
            raise EdgeError(ErrorCode.CONFIG, "识别配置不完整")
        if not callable(getattr(self._engine, "recognizeFrameByWorker", None)):
            raise EdgeError(ErrorCode.CONFIG, "识别引擎不支持色环四键直出")
        if not self._capabilityAvailable:
            self._inited = True
            if self._logger is not None:
                self._logger.error(
                    MODULE_NAME,
                    "识别能力不可用：色环三表未就绪，识别请求只回空清单",
                )
            return
        self._engine.loadModel("")
        self._inited = True
        if self._logger is not None:
            self._logger.info(MODULE_NAME, "色环识别初始化完成")

    ## @brief 生命周期启动：只做初始化，不预启任何worker
    #  @return 无
    def start(self) -> None:
        self.init()

    ## @brief 生命周期停止：中断全部识别线程并清空实例
    #  @return 无
    def stop(self) -> None:
        with self._triggerLock:
            self._stopping = True
            workers = list(self._workers.values())
            self._workers = {}
            self._pendingFrames.clear()
        for worker in workers:
            worker.stop()

    ## @brief 前置校验后拉起对应worker并立即返回
    #  @param workerId 工作线程编号
    #  @param requestId 上位机请求标识
    #  @param frames 本轮流式帧
    #  @return 成功拉起返回 True；未初始化、编号非法、缺帧或worker忙返回 False
    def trigger(self, workerId: int, requestId: str,
                frames: tuple[bytes, ...] = ()) -> bool:
        if not self._capabilityAvailable:
            self.logRecognitionInfo("识别能力不可用, 不触发扫描")
            return False
        with self._triggerLock:
            if self._stopping:
                return False
            if not self._inited or workerId < 1 or workerId > len(self._saveDirs):
                self.logRecognitionError(
                    EdgeError(ErrorCode.CONFIG, f"识别触发参数非法: {workerId}"),
                )
                return False
            if not frames:
                self.logRecognitionInfo(f"worker-{workerId} 缺少帧, 跳过扫描")
                return False
            active = self._workers.get(workerId)
            if active is not None and active.isRunning():
                if self._queueWhileBusy:
                    queue = self._pendingFrames.setdefault(workerId, deque())
                    if len(queue) >= MAX_PENDING_FRAMES_PER_WORKER:
                        self._droppedFrameCount += 1
                        self.logDroppedFrames(workerId)
                        return False
                    queue.append((requestId, frames))
                    return True
                self._droppedFrameCount += 1
                self.logDroppedFrames(workerId)
                return False
            worker = self.buildRecognitionWorker(workerId, requestId, frames)
            self._workers[workerId] = worker
            worker.start()
        if self._logger is not None:
            self._logger.info(MODULE_NAME, f"已拉起 worker-{workerId}")
        return True

    ## @brief 自检预留空接口；带模块前缀规避与 c4 全局重名
    #  @return 无
    def selfCheckRecognition(self) -> None:
        return None

    ## @brief worker成功回调：只做轻量转发
    #  @param workerId 工作线程编号
    #  @param ack 应答帧
    #  @param requestId 上位机请求标识
    #  @return 无
    def onRecognitionWorkerResult(self, workerId: int, ack: AckFrame,
                                  requestId: str) -> None:
        self._releaseWorker(workerId)
        try:
            self._sink.onRecognitionResult(workerId, ack, requestId)
        finally:
            self._startNextPending(workerId)

    ## @brief worker失败回调：只做轻量转发
    #  @param workerId 工作线程编号
    #  @param exception 业务异常
    #  @return 无
    def onRecognitionWorkerError(self, workerId: int, exception: Exception) -> None:
        self._releaseWorker(workerId)
        try:
            self._sink.onRecognitionError(workerId, exception)
        finally:
            self._startNextPending(workerId)

    ## @brief 释放已结束的worker实例
    #  @param workerId 线程编号
    #  @return 无
    def _releaseWorker(self, workerId: int) -> None:
        with self._triggerLock:
            self._workers.pop(workerId, None)

    ## @brief 启动该worker下一个排队帧轮
    #  @param workerId 线程编号
    #  @return 无
    def _startNextPending(self, workerId: int) -> None:
        if not self._queueWhileBusy or self._stopping:
            return
        with self._triggerLock:
            if self._stopping:
                return
            queue = self._pendingFrames.get(workerId)
            if not queue or workerId in self._workers:
                return
            requestId, frames = queue.popleft()
            worker = self.buildRecognitionWorker(workerId, requestId, frames)
            self._workers[workerId] = worker
        worker.start()

    ## @brief 供验收举证读取当前worker映射
    #  @return workerId到线程实例的快照
    def getActiveWorkers(self) -> dict[int, RecognitionWorker]:
        with self._triggerLock:
            return dict(self._workers)

    ## @brief 供验收举证读取被丢弃的帧轮数
    #  @return 累计丢弃次数
    def getDroppedFrameCount(self) -> int:
        with self._triggerLock:
            return self._droppedFrameCount

    ## @brief 丢帧日志出口；按抽样间隔记一条，避免逐帧刷屏
    #  @param workerId 线程编号
    #  @return 无
    def logDroppedFrames(self, workerId: int) -> None:
        if self._droppedFrameCount % self._droppedFrameLogInterval != 0:
            return
        self.logRecognitionInfo(
            f"worker-{workerId} 上一轮扫描未结束, 本轮帧已丢弃 "
            f"累计 {self._droppedFrameCount} 次",
        )

    ## @brief 新建本轮识别线程实例
    #  @param workerId 工作线程编号
    #  @param requestId 上位机请求标识
    #  @param frames 本轮流式帧
    #  @return 识别线程
    def buildRecognitionWorker(self, workerId: int, requestId: str,
                               frames: tuple[bytes, ...]) -> RecognitionWorker:
        return RecognitionWorker(
            workerId, requestId, self._saveDirs[workerId - 1],
            self._engine, self._logger,
            self.onRecognitionWorkerResult, self.onRecognitionWorkerError,
            frames,
        )

    ## @brief 统一的错误日志出口，异常码使用 code.name
    #  @param error 业务异常
    #  @return 无
    def logRecognitionError(self, error: EdgeError) -> None:
        if self._logger is not None:
            self._logger.error(
                MODULE_NAME, f"识别门面 {error.code.name}: {error}", exception=error,
            )

    ## @brief 普通信息日志出口
    #  @param message 日志内容
    #  @return 无
    def logRecognitionInfo(self, message: str) -> None:
        if self._logger is not None:
            self._logger.info(MODULE_NAME, message)
