"""识别引擎接口定义。

## 新人必读：本接口与生产实现的关系
生产引擎 `ColorBandEngine` 按"三方法契约"实现（不继承本 ABC，采用鸭子类型）：
`loadModel` / `recognizeFrameByWorker` / `degradedItemsForWorker`。
装配层与控制层只依赖本接口类型，不关心内部算法。
下方 `infer` 为早期检测模型（YOLO/rknn）时期的预留签名，当前色环识别不使用。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from edge.interfaces.i_camera import FrameImage

## @brief 单条检测结果，键含类别、置信度与框坐标
DetectionItem = dict[str, object]


## @brief 推理引擎契约；控制层永远留在 Python 侧
class IRecognitionEngine(ABC):
    ## @brief 加载模型；同一实例只加载一次
    #  @param path 模型文件路径
    #  @return 无
    @abstractmethod
    def loadModel(self, path: str) -> None:
        ...

    ## @brief 对单张图执行推理
    #  @param image 图像字节
    #  @return 检测结果列表
    @abstractmethod
    def infer(self, image: FrameImage) -> list[DetectionItem]:
        ...
