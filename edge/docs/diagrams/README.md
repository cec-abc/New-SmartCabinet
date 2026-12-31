# 需求规格说明 图源（Visio 原生 .vsd，双击即编辑）

## Word 里直接编辑
在《软件需求规格说明》里**双击任意一张图** → 自动打开 Visio 2010 进入编辑 → 改完在图外单击 → Word 里的图自动更新。

## 图集文件
`需求规格图集_11页.vsd`：一个文件 11 页（每页一张图），Visio 2010 直接打开。

## 单图文件
`fig1_system.vsd` ~ `fig11_interfaces.vsd`，按需单独取用或"插入→对象"。

## 修改约定
- 图内容改动后，请同步核对正文对应章节文字表述（两者须一致）；
- 重新生成：`E:\tempFile\gen_pretty2.py` → `gen_pretty2.ps1`（Visio COM 绘制，页面已缩放到版心大小）→ `embed_v2.py`（嵌入 Word）。
