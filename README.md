简体中文 | [English](README_en.md)

<p align="center"><img src="design/macos-app.png" alt="字幕工坊" width="128"/></p>

## 字幕工坊 · Mac 版

在 [GitHub 正式版](https://github.com/JasperJiang/video-subtitle-extractor/releases/latest) 下载 `macOS-arm64.dmg` 结尾的文件，打开后把「字幕工坊」拖到「应用程序」。适用于 Apple Silicon，当前安装包未经过 Apple 公证。

从 v2.3 起，使用「字幕工坊 → 检查更新…」或「设置 → 通用 → 检查更新」获取后续正式版。手动检查会自动下载并验证签名，任务和预览结束、草稿处理完后自动重启安装。可在设置里取消。启动时检查只在设置中提示版本，不会下载。旧版首次升级需要手动安装。

## 项目简介

![License](https://img.shields.io/badge/License-Apache%202-red.svg)
![python version](https://img.shields.io/badge/Python-3.12+-blue.svg)
![support os](https://img.shields.io/badge/OS-Windows/macOS/Linux-green.svg)  

Video-subtitle-extractor (VSE) 是一款将视频中的硬字幕提取为外挂字幕文件(srt格式)的软件
主要实现了以下功能：

- 提取视频中的关键帧
- 检测视频帧中文本的所在位置
- 识别视频帧中文本的内容
- 过滤非字幕区域的文本
- 去除水印、台标文本、原视频硬字幕，可配合：[video-subtitle-remover (VSR) ](https://github.com/YaoFANGUK/video-subtitle-remover/tree/main)
- 去除重复字幕行，生成srt字幕文件/txt文本文件
- 支持视频字幕**批量提取**
- 多语言：支持**简体中文（中英双语）**、**繁体中文**、**英文**、**日语**、**韩语**、**越南语**、**阿拉伯语**、**法语**、**德语**、**俄语**、**西班牙语**、**葡萄牙语**、**意大利语**等**87种**语言的字幕提取
- 多模式：
  - **快速**：（推荐）使用轻量模型，快速提取字幕，可能丢少量字幕、存在少量错别字
  - **自动**：（推荐）自动判断模型，CPU下使用轻量模型；GPU下使用精准模型，提取字幕速度较慢，可能丢少量字幕、几乎不存在错别字
  - **精准**：（不推荐）使用精准模型，GPU下逐帧检测，不丢字幕，几乎不存在错别字，但速度**非常慢**

> 请优先使用快速/自动模式，如果前两种模式存在较多丢字幕轴情况时，再使用精准模式
 
<p style="text-align:center;"><img src="design/demo.png" alt="demo.png"/></p>

**项目特色**：

- 采用本地进行OCR识别，无需设置调用任何API，不需要接入百度、阿里等在线OCR服务即可本地完成文本识别
- 支持GPU加速，GPU加速后可以获得更高的准确率与更快的提取速度

**使用说明**：

- 有使用问题请加群讨论，QQ群：210150985（已满）、806152575（已满）、816881808（已满）、295894827

- 点击【打开】后选择视频文件，调整字幕区域，点击【运行】
  - 单文件提取：打开文件的时候选择**单个**视频
  - **批量提取**：打开文件的时候选择**多个**视频，确保每个视频的分辨率、字幕区域保持一致

- 去除水印文本/替换特定文本：
> 如果视频中出现特定的文本需要删除，或者特定的文本需要替换，可以编辑 ``backend/configs/typoMap.json``文件，加入你要替换或去除的内容

```json
{
	"l'm": "I'm",
	"l just": "I just",
	"Let'sqo": "Let's go",
	"Iife": "life",
	"威筋": "威胁",
  	"性感荷官在线发牌": ""
}
```

> 这样就可以把文本中出现的所有“威筋”替换为“威胁”，所有的“性感荷官在线发牌”文本删除

- 视频以及程序路径请**不要带中文和空格**，否则可能出现未知错误！！！

 > 如：以下存放视频和代码的路径都不行
 >
 > D:\下载\vse\运行程序.exe（路径含中文）
 >
 > E:\study\kaoyan\sanshang youya.mp4 （路径含空格） 

- 直接下载压缩包解压运行，如果不能运行再按照下面的教程，尝试源码安装conda环境运行

**下载地址**：<a href="https://github.com/YaoFANGUK/video-subtitle-extractor/releases"> Release </a>

> **有任何改进意见请在ISSUES和DISCUSSION中提出**

> NVIDIA官方提供了各GPU型号的计算能力列表，您可以参考链接: [CUDA GPUs](https://developer.nvidia.com/cuda-gpus) 查看你的GPU适合哪个CUDA版本

> NVIDIA 50系显卡需要使用cuda12.8.0及以上版本, 但Paddle3.3.1目前仍未支持，所以建议使用Directml通用版本

**识别模式选择说明**：
|    模式名称    | GPU | OCR模型尺寸 | 字幕检测引擎 | 备注 |
|---------------|-----|---------|------|------|
|    快速        | 有/无 | 迷你  | VideoSubFinder | |
|    自动  | 有| 大  | VideoSubFinder |  推荐   |
|    自动  | 无| 迷你  | VideoSubFinder |  推荐   |
|    精准        | 有/无| 大  | VSE | 非常慢 |
> Windows/Linux/MacOS环境下字幕检测引擎都是VideoSubFinder

## 演示

- GUI版：[点击查看GPU版本源码运行的安装教程 👈](https://www.bilibili.com/video/bv11L4y1Y7Tj)

<p style="text-align:center;"><img src="https://github.com/YaoFANGUK/video-subtitle-extractor/raw/main/design/demo.gif" alt="demo.gif"/></p>


## 源码使用说明

#### 1. 安装 Python

请确保您已经安装了 Python 3.12+

- Windows 用户可以前往 [Python 官网](https://www.python.org/downloads/windows/) 下载并安装 Python
- MacOS 用户可以使用 Homebrew 安装：
  ```shell
  brew install python@3.12
  ```
- Linux 用户可以使用包管理器安装，例如 Ubuntu/Debian：
  ```shell
  sudo apt update && sudo apt install python3.12 python3.12-venv python3.12-dev
  ```

#### 2. 安装依赖文件

请使用虚拟环境来管理项目依赖，避免与系统环境冲突

（1）创建虚拟环境并激活
```shell
python -m venv videoEnv
```

- Windows：
```shell
videoEnv\\Scripts\\activate
```
- MacOS/Linux：
```shell
source videoEnv/bin/activate
```

#### 3. 创建并激活项目目录

切换到源码所在目录：
```shell
cd <源码所在目录>
```
> 例如：如果您的源代码放在 D 盘的 tools 文件夹下，并且源代码的文件夹名为 video-subtitle-extractor，则输入：
> ```shell
> cd D:/tools/video-subtitle-extractor-main
> ```

#### 4. 安装合适的运行环境

本项目支持 CUDA（NVIDIA显卡加速）、CPU（无 GPU）、DirectML（AMD、Intel等GPU/APU加速）、ONNX四种运行模式

##### (1) CUDA（NVIDIA 显卡用户）

> 请确保您的 NVIDIA 显卡驱动支持所选 CUDA 版本

- 推荐 CUDA 11.8，对应 cuDNN 8.6.0

- 安装 CUDA：
  - Windows：[CUDA 11.8 下载](https://developer.download.nvidia.com/compute/cuda/11.8.0/local_installers/cuda_11.8.0_522.06_windows.exe)
  - Linux：
    ```shell
    wget https://developer.download.nvidia.com/compute/cuda/11.8.0/local_installers/cuda_11.8.0_520.61.05_linux.run
    sudo sh cuda_11.8.0_520.61.05_linux.run
    ```
  - MacOS 不支持 CUDA

- 安装 cuDNN（CUDA 11.8 对应 cuDNN 8.6.0）：
  - [Windows cuDNN 8.6.0 下载](https://developer.download.nvidia.cn/compute/redist/cudnn/v8.6.0/local_installers/11.8/cudnn-windows-x86_64-8.6.0.163_cuda11-archive.zip)
  - [Linux cuDNN 8.6.0 下载](https://developer.download.nvidia.cn/compute/redist/cudnn/v8.6.0/local_installers/11.8/cudnn-linux-x86_64-8.6.0.163_cuda11-archive.tar.xz)
  - 安装方法请参考 NVIDIA 官方文档

- 安装 PaddlePaddle GPU 版本（CUDA 11.8）：
  ```shell
  pip install paddlepaddle-gpu==3.3.1 -i https://www.paddlepaddle.org.cn/packages/stable/cu118/
  pip install -r requirements.txt
  ```

##### (2) DirectML（AMD、Intel等GPU/APU加速卡用户）

- 适用于 Windows 设备的 AMD/NVIDIA/Intel GPU
- 安装 ONNX Runtime DirectML 版本：
  ```shell
  pip install paddlepaddle==3.3.1 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
  pip install -r requirements.txt
  pip install -r requirements_directml.txt
  ```

##### (3) ONNX (适合macOS、AMD ROCm等环境加速用户, 基础环境与DirectML方式一致，未测试！)

- 使用这个方式部署请勿反馈Issues
- 适用于 Linux 或 macOS 设备的 AMD/Metal GPU/Apple Silicon GPU
- 安装 ONNX Runtime DirectML 版本：
  ```shell
  pip install paddlepaddle==3.3.1 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
  pip install -r requirements.txt

  # 阅读文档 https://onnxruntime.ai/docs/execution-providers/
  # 根据你的设备选择合适的执行后端, 参考requirements_directml.txt文件修改成合适你环境的依赖

  # 例如:
  # requirements_coreml.txt
  #   paddle2onnx==1.3.1
  #   onnxruntime-coreml==1.13.1

  pip install -r requirements_coreml.txt
  ```

##### (4) CPU 运行（无 GPU 加速）

- 适用于没有 GPU 或不希望使用 GPU 的情况
- 直接安装 CPU 版本 PaddlePaddle：
  ```shell
  pip install paddlepaddle==3.3.1 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
  pip install -r requirements.txt
  ```

#### 5. 运行程序

- 运行图形化界面版本（GUI）

```shell
python gui.py
```

#### 字幕工坊 · macOS 窗口操作

在 Mac 上，左上角的红色按钮或 ⌘W 只关闭窗口，正在运行的任务会继续。点击 Dock 图标可重新打开窗口。⌘Q 退出应用并停止任务。

| 快捷键 | 操作 |
| --- | --- |
| ⌘O | 打开视频 |
| ⌘M | 最小化窗口 |
| ⌃⌘F | 进入或退出全屏 |
| ⌘1 | 返回字幕迁移工作区 |
| 空格 | 播放或暂停字幕迁移预览 |
| ← / → | 字幕迁移预览中快退或快进，默认各 5 秒 |
| Shift + ← / → | 暂停并按视频帧率后退或前进一帧 |
| ⌘ + ← / → | 后退或前进 5 秒 |
| ⌘, | 打开独立的设置窗口 |

#### macOS 字幕迁移

Mac 主窗口只保留「字幕迁移」。按 ⌘, 打开「通用」「OCR 识别」「视频处理」和「高级」设置，可选择默认目录、识别模式、硬件加速、分词和调试选项。A 提供字幕，B 提供最终画面和音轨。两侧可以分别拖入视频，也可以拖入 SRT 或 ASS。左上角选择任务类型。

**性能模式**　在「设置 → 视频处理」选择，默认「均衡」。每次开始提取时读取一次，已运行的提取不受后续设置变化影响。双语使用多个模型时沿用同一份设置。

| 模式 | 字幕定位线程 | OCR 线程 | 提取进程优先级 |
| --- | ---: | ---: | --- |
| 节能 | 2 | 1 | 更低 |
| 均衡 | 3 | 2 | 较低 |
| 高性能 | 6 | 自动 | 正常 |

「字幕定位线程上限」设为 0 时跟随模式，已有的非零设置可以进一步限制定位线程。表中数值是各环节的并行参数，实际 CPU 占用还取决于解码、分辨率和字幕密度。性能模式不切换 OCR 模型或降低采样频率。识别前会按选框裁剪并保留少量边缘，建议将每行字幕的笔画完整圈入框内。

| 任务 | 输入和结果 |
| --- | --- |
| 完整迁移 | 选择 A 和 B，手动确认匹配后依次提取、校时、封装。导入字幕可跳过提取。 |
| 分步执行 | 依次手动执行所需步骤，可查看原稿、复查校时结果并重新封装。 |
| 只提取字幕 | 选择 A，直接在预览画面中框选字幕，导出 SRT 或 ASS。多选或拖入多个视频可批量加入队列。 |
| 只同步时间轴 | 导入 SRT 或 ASS，按下方方法校时，生成同格式字幕文件。 |
| 只封装视频 | 导入已对齐的字幕和 B，直接封装，沿用原时间码。 |
| 同步后封装 | 导入已有字幕，校时后自动用本次同步结果封装到 B。两步作为一项任务执行，校时失败会停止本项。 |

**调整提取框**　在「完整迁移」「分步执行」或「只提取字幕」中，拖动 A 上的绿色框可以移动选区，拖动边或角可以调整大小。在框外拖动或按住 Shift 拖动可以重新画框。手动画框后会取消「优先内封文本字幕」，使用 OCR 识别框内字幕。每个队列任务独立保存选区。新任务的单语提取框默认覆盖底部 30%。按「清除选框」可重新选取。

**放大选框**　点击 A 上方的「放大选框」。窗口内可播放、暂停、拖动进度条，按需放大至 400%，滚动查看画面。「定位选框」会滚动至当前区域。选择「应用提取框」确认，取消则保留之前的选区。

**批量提取**　「批量提取…」把多选的视频作为独立提取任务加入同一列表。可先编辑一项，再选中它，点击「复用提取框」将区域应用到其他等待提取的任务并启用 OCR。右键可在 Finder 定位输入和结果。已完成的任务可手动重新排队，同名输出会自动编号。点击「运行日志」可查看处理详情。

**同步方法**　只有 B 和字幕时可手动设置整体偏移。加上 A 后默认手动校时。只有点击「自动匹配」才会抽查画面，点击「撤销自动匹配」可恢复上一次自动匹配前的时间轴和预览位置。「只同步时间轴」和「同步后封装」还可以选择「音轨同步」，使用 Sushi 对照两版音轨。可分别选择音轨，默认优先使用标记为默认的音轨，并利用 A 的章节辅助校时。可使用 WAV 等音频文件，封装时 B 必须是视频。两版声音内容差异较大时建议使用画面匹配。

**任务列表**　默认点击「加入并开始队列」会将当前任务放到队尾，按列表顺序执行所有等待中的任务。要先设置多项，点击「仅加入队列」，再点「＋ 添加任务」。在「设置 → 通用」中关闭「默认加入并开始队列」后，主按钮只执行当前任务。「分步执行」始终手动控制。每项单独保存操作类型、匹配点、偏移、字幕样式和输出选项。可上移、下移、编辑或移除任务。点击「开始队列」后逐项自动执行，未加入的草稿不会执行。

**添加任务**　点击「＋ 添加任务」从「完整迁移」开始。字幕语言、OCR 模式、另存 TXT 和输出目录使用「设置」里的默认值。双语、选框、字幕样式、另存 SRT / ASS 和封装格式等选项不会沿用上一项。编辑已有任务或返回当前草稿时保留原配置。上次导入目录和预览步长仍会记住。

**双语画面字幕**　在「完整迁移」「只提取字幕」或「分步执行」中导入视频 A，勾选「双语字幕」。上方语言沿用当前设置，下方语言默认日文。确认语言顺序即可开始，应用会直接识别画面。外部 SRT / ASS 仍按原文件处理。

1. 默认扫描画面底部 45%，无需给两种语言分别画框。如果字幕超出范围或混入台标，可以调整一个绿色框，或点击「恢复默认范围」。
2. 每条字幕都会重新分组。应用先拼合同一行的文字，再结合文字特征、行距和本片的字号差异判断上下分界。上方一行配下方三行、上方两行配下方一行可以交替出现。只出现一种语言时，另一组可以留空。纯汉字人名、数字或两种语言排版很相似时可能误分，建议先分步提取并预览。
3. 可选「保留双语」「仅上方语言」「仅下方语言」。封装时还可选「独立双字幕轨」，在播放器里切换语言。勾选「默认显示」时，上方语言为默认轨。另存的 SRT 为合并的多行文本。
4. 展开「字幕样式」可分别编辑上下两种语言的字体、字号、颜色和背景。使用 ASS 或 MKV 保留两套样式。合并双语到 MP4、MOV 或 WebM 时使用多行文本，外观由播放器控制。

识别范围、语言、输出方式和两套样式会随队列任务保存。「复用提取框」仅复制识别范围。旧双语任务会自动合并原来的两个框。

**运行中追加**　队列执行时点击「＋ 添加任务」，可以预览视频、选取字幕区域、手动或自动匹配。点击「追加到队尾」后，任务会按顺序自动执行。批量提取也会依次追加。编辑期间如果原队列已结束，确认新任务后会自动开始。停止匹配只影响当前草稿，停止队列需返回任务列表。「分步执行」可在队列结束后使用。

**运行中调整**　选中「等待中」的任务，可用「上移」「下移」调整执行顺序，或点「编辑任务」修改设置。保存后任务保留在原位置，取消编辑则沿用原设置。编辑时，排在前面的任务照常执行。轮到正在编辑的任务时，队列会等你保存或取消后再自动继续。

要移除等待中的任务，点击或右键选择「移出队列」。当前任务会继续执行，源文件和已导出的文件都会保留。

**保存与恢复**　任务加入队列后，应用会自动保存任务设置、顺序、执行状态和导出路径。正常退出或意外中断后，重新打开应用即可看到原列表。点击「继续队列」执行等待中的任务，已完成项不会重复运行。失败项会保留出错原因，可选中后点击「重新排队」，也可以编辑保存后再执行。未加入队列的草稿和未保存的编辑不会恢复。

**断点续跑**　停止队列或应用中断时，当前任务会回到「等待中」。如果提取或校时已完成，继续时会核对输入文件并复用保存的字幕。仍在进行的 OCR、校时或封装步骤会从这一步的开头重做。请保留原始视频和字幕文件。编辑任务或更换输入文件后，应用会重新处理。

**清理记录**　选中任务点「移出队列」，或点「清除已完成」批量移除完成记录。原文件和已导出文件都会保留。macOS 安装版将队列和续跑用的字幕保存在 `~/Library/Application Support/com.jasperjiang.video-subtitle-extractor/migration-queue.sqlite3`，完成或移除任务时会清理相应的临时字幕。

**联动播放**　拖动 B 对齐画面后，按空格从新位置一起播放。A 按原速播放，B 根据相邻匹配点调整速度，预览与导出使用同一套时间换算。负偏移导致 B 尚未开始时，或 A 播放到已标记的删减段时，B 会暂时停住，进入对应片段后自动继续。分步执行中确认匹配后，拖动 B 会带动 A 定位；要修改偏移，请先点「重新匹配」。

**预览跳转**　点击视频下方的「步长」，可分别设置快退和快进秒数（0.1 至 600 秒），设置会自动记住。按 ← / → 或点击快退、快进按钮即可跳转。双视频以 A 为基准，B 按匹配点联动，跳转不会改动匹配点。播放时跳转后继续播放，暂停时停在新位置。

**ASS 处理**　预览显示对白文本。单独同步保留 ASS 文稿的样式、位置和行内特效。封装到 MKV 时保留 ASS 字幕轨，播放设备仍需有相应字体。MP4、MOV、M4V 和 WebM 会转换成文本字幕，同时出现的双语对白合并显示。需要另存带样式的文件时，在「字幕样式」中勾选「另存 ASS」。

1. 选好两版视频后，先在 A 定位，再拖动 B 找到同一画面，点击「吻合」保存匹配点。若两版时间一致，可直接点「吻合」。只有一个点时，全片使用这一处的偏移。偏移为 +2 秒时，A 的 00:10 对应 B 的 00:12。
2. 点击时间轴空白位置即可预览，点击「新增匹配点」或微调 B 可保存新点。调整后的点需要重新判断。「吻合」和「可接受」都能通过。若 B 删掉一段内容，请在 A 上标出起点和终点，把两个点分别对准 B 上剪辑处的前后画面，再在起点勾选「跳过此点到下一点的字幕」。跨边界台词会暂停导出。
3. 选择识别语言和区域。默认优先读取 A 的第一条可转换文本字幕轨，取消勾选可强制使用 OCR。完整迁移任务会依次提取、对齐、封装。分步模式可以单独执行任一步，重新匹配会保留已提取的原稿。仅提取时只放入 A。
4. 已有对应 A 的字幕时，请先选好 A 和 B，再导入字幕。已有对应 B 的字幕时，只需导入 B 和字幕，预览后确认即可封装。默认在 B 的文件名末尾加上 `-C`，例如 `片名.mkv` 会默认导出 `片名-C.mkv`。封装时默认关闭「另存 SRT」，可按需另存 SRT 和 TXT。重名时自动加序号。可更改目录和文件名。

点击「自动匹配」后，应用按片长设置 2 至 24 个初始点，疑难片段最多增补 4 个，手动添加不受此限制。每次在预计位置前后约 3 秒内比较画面中上部，音量不参与评分。点击「下一处待核对」可跳到黄、红点。长片头、不同剪辑、裁剪或静止镜头可能导致误判，建议在变化处增加匹配点。相邻点之间按比例换算时间，首尾沿用最近点的偏移。

输出默认跟随 B 的扩展名，支持 MP4、MOV、M4V、MKV 和 WebM。也可指定 MP4 或 MKV。应用复制 B 的原有流并加入可开关字幕，播放器决定是否采用默认标记。若原轨道与容器不兼容，请选择兼容格式。回读检查通过后才发布文件。

**字幕样式**　使用 SRT 或 OCR 字幕时，展开「字幕样式」，在 B 画面预览字体、字号、粗细和文字颜色。默认使用白字、细黑描边和透明背景。勾选「背景色」可选颜色和不透明度。字号以 1080p 为基准，随画面高度缩放。样式只保存在当前任务里，点击「恢复默认」即可还原。已完成校时的任务只需重新封装。

MKV 使用 ASS 字幕轨。MP4、MOV 和 M4V 会将字体和颜色写入 mov_text 轨道，实际显示受播放器和设备可用字体影响。WebM 使用 WebVTT，外观由播放器控制。勾选「另存 ASS」可额外保留包含样式的字幕文件，单独的 SRT 不包含在这里设置的样式。

#### 命令行版本（CLI）

```shell
python ./backend/main.py
```

## 常见问题与解决方案

#### 1. 运行不正常/没有结果/cuda及cudnn问题

解决方案：根据自己的显卡型号、显卡驱动版本，安装对应的cuda与cudnn

#### 2. 7z文件解压错误

解决方案：升级7-zip解压程序到最新版本

## 赞助
<img src="https://github.com/YaoFANGUK/video-subtitle-extractor/raw/main/design/sponsor.png" width="600">
<a href="https://curl.qcloud.com/EzqISIUA"><img src="https://dscache.tencent-cloud.cn/upload//IM%20%E8%81%8A%E5%A4%A9%E6%9C%BA%E5%99%A8%E4%BA%BA%20345_200-21ff97440b851f1df26d4f8866ac4dfa3ecf3933.png" width="300"></a>
<a href="https://curl.qcloud.com/fGvQee9x"><img src="https://dscache.tencent-cloud.cn/upload/nodir/01-e662c34e7f996071360fec3e9f5a1f0c2c3bea5d.jpg" width="300"></a>

