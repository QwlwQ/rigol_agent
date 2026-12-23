# 双相机屏幕配准诊断

比较正式视觉节点发布的 MindVision 与 D435i 彩色屏幕拉正图。诊断范围从两张拉正图的像素对应关系开始，到预测的 D435i 拉正像素为止。深度反投影、触控笔实际接触点及手眼误差需要单独测量。

## 用已有标注检查当前仿射精度

在项目根目录使用 zsh 运行以下命令。系统 Python 的 OpenCV、NumPy 和 TkAgg 可配套使用，`-s` 用于避开本机用户目录中的其他版本。

```zsh
cd /home/cjailab/Desktop/rigol_agent
diag() { /usr/bin/python3 -s scripts/vision/diagnose_stereo_registration.py "$@"; }
id=20261209_160939
diag analyze --id "$id" --homography --reference 20261202_181809
xdg-open "data/diagnostics/stereo_registration/results/$id/report.md"
```

这一步可离线完成。`diag` 是当前 zsh 终端的函数，在新终端里重新执行上面的定义即可。要复核已有点，运行 `diag annotate --id "$id"`，保存后再执行 analyze。

先读报告中的 **vision_affine** 行。它给出当前视觉端 XML 矩阵在 validation 点上的 RMS 和最大像素误差。**y_minus_15** 是旧版本，**reference_H** 是参考实验的单应矩阵。只查看当前仿射时，`diag analyze --id "$id"` 即可；上例保留了已有实验的对照项。若报告没有 vision_affine，检查本机视觉工作空间的 `configs/screen_registration.xml` 是否可读，再重算。已有报告只有在重算时才会更新。

在 points.csv 中按 description 找 Measure 或 CH3。`vision_affine_error` 是仿射预测点到 D435i 标注点的距离，`add_x_after_affine` 和 `add_y_after_affine` 是预测点还需移动的像素量（正值向右、向下）。用新的静止摆位评估冻结的矩阵，可以测出换摆位后的配准误差。

每个实验 ID 对应以下四处文件，根目录为 `data/diagnostics/stereo_registration/`。

| 位置 | 建议查看 |
|---|---|
| input/ID | 两张正式拉正 PNG，实时组还有两张相机原图。experiment.json 记录来源、哈希、时间戳、可获得的状态和参数 |
| annotations/ID.json | 同名物理特征在两图中的位置、编号、描述及 fit/validation 分组 |
| overlays/ID | overlay_50.png、overlay_alpha.png、灰度图和 Canny 图。edges.png 中紫色为工业边缘，绿色为 D435i，白色表示重合。zoom 系列从左到右为工业、D435i 和叠加，三者裁相同坐标并放大两倍 |
| results/ID | 先看 landmark_pairs.png 核对特征，再看 identity_vectors.png 和 report.md。points.csv 给出逐点误差及异常标记，statistics.json 含标准差、各区统计、矩阵和内点比例 |

```zsh
diag overlay --id "$id" --alpha 0.65 --canny 40 120 --roi 1100 0 190 110
```

修改 alpha 只改变可调叠加图及对应局部放大图。默认另存 50% 叠加；模糊、反光及曝光差异都可能造成彩边，应回到特征点核对。重做 overlay/analyze 会更新该实验的派生结果，可以反复运行。

## 标注和统计约定

1. 先确定拟合和独立验证用的特征，两个集合均应覆盖四周和中部。建议至少 15 对，避免集中在通道卡片一行。屏幕和波形应静止。在两张图中看得清的同一网格交点、同一箭头尖端或同一控件拐角都可使用。看不清的点可跳过。
2. 在标注窗口选 fit 或 validation，填备注，先点左图再点右图，成对后自动编号。工具栏可分别框选放大或平移；再次点当前工具即可恢复标点。选中表格行可删除、重标或更新备注及分组。Ctrl+Z 撤销，Ctrl+S 保存。重新打开同一 ID 自动加载上次标注，校验原图哈希。
3. 误差为预测 D435i 像素减去 D435i 标注，图像右、下为正。identity 即 I−D。箭头从工业图上的点出发沿误差方向绘制，默认放大 2 倍，`--arrow-scale 1` 显示实际长度。将工业点移向 D435i 对应点时方向相反。
4. Mean 为欧氏距离均值，RMS 为距离平方均值的平方根，标准差按总体计算。区域可重叠：左/右、上/下分别取横纵三等分的两端；边缘取任一边向内 20%。解释区域差异时同时检查样本数。仅在确认**有效显示区域**宽高后可用 `--screen-mm W H` 生成逐点物理误差列。
5. vision_affine 从正式视觉端的 configs/screen_registration.xml 读取 2×3 矩阵。逐点修正量是 D435i 标注坐标减去该矩阵的预测坐标。y_minus_15 仅用于比较旧算法 max(0,y−15)。fitted_y 使用 fit 点最小化裁剪后的纵向残差平方和。homography 使用 fit 点 RANSAC 求工业拉正图 → D435i 拉正图的 H（默认阈值 3 px，可调 `--ransac`）。H 至少需要四个分布良好的、不共线的拟合点及独立验证点。所有方法在**相同验证点**上报告，包括残差超过阈值的验证点；points.csv 中 fit_inlier 属于训练掩码，H_outlier 是逐点残差超阈标记。查看结果后再据此挑点、改阈值，会消耗这组验证数据的独立性。

## 采集下一姿态

使用已运行的视觉节点，保持示波器、画面内容和相机静止。工具只订阅话题，Piper 反馈可缺省。若视觉端手动关闭过裁切图发送，Qt 中点击“屏幕分割重投影显示”。

```zsh
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
id="screen_$(date +%Y%m%d_%H%M%S)"
diag capture --id "$id"
diag annotate --id "$id"
diag analyze --id "$id"
xdg-open "data/diagnostics/stereo_registration/results/$id/report.md"
```

上述命令沿用本页前面定义的 diag 函数。标注时将 Measure 和至少一个通道特征设为 validation，先点工业图，再点 D435i 图上的同一特征，Ctrl+S 保存并关闭窗口后运行 analyze。若视觉端尚未启动，从项目根目录运行 `./scripts/start_rigol_agent.sh --vision-only` 打开视觉、rosbridge、视频和 Qt。需要同时记录摆位时，可提前准备如下 JSON，在 capture 后附加 `--metadata /tmp/A01.json`。同一 ID 的输入不会覆盖。

```json
{"stage":"A","scope_pose":"水平倾斜01","scope_position":"左移01","piper_pose_id":"固定01"}
```

四路 ROS 图像取发布时间在给定窗口内的一组。该时间窗口不保证硬件同时曝光。末端位姿、关节状态独立保存时间差，缺失为 null。正式节点在内部使用逐帧四角和透视矩阵，现有图像与参数话题未携带同帧的这两项。若有正式端另行导出的记录，可随 metadata 提供 raw_corners、warp_corners、raw_to_rect，并标明两路、时间戳、单位及角点顺序。工具另用已有离线算法在原图及实时参数上复算，保存在 geometry_replay.json 和 *_raw_boundaries.png；黄线为复算检测轮廓，青线为边界调整后的四边形。这些输出不参与统计，也不能替代同帧正式端记录。

已有正式导出图可用 `diag import --id 自定ID --pair 图像目录`。目录内须有 rgb_screen.png 和 rgbd_screen.png，均为未经标注的 1290×810 PNG。应确认来源，保留原始时间戳；工具能校验格式、尺寸与哈希，外部导入图的同步性须由采集记录证明。

多姿态按 A（固定 Piper 移动或倾斜示波器）、B（固定示波器改变 Piper 姿态）、C（两者同时变化）逐组采集。先冻结参考组矩阵，再用 --reference 在各组验证点上检验。分别报告同姿态拟合、跨姿态固定映射、最差工况及重复标注误差。两次不同日期的采集不能代替这三组受控实验。

## 正式代码核对

视觉工作区为 /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test。

| 正式代码（相对于视觉工作区） | 对诊断的意义 |
|---|---|
| src/devices/camera/{mv_video_capture,d435i_video_capture}.cpp；src/base/VisionModule.cpp:124–151 | 工业和彩色 RGB-D 分线程采集。rgbd_cam_raw 是 D435i 彩色图，另有深度流 |
| src/base/VisionModule.cpp:180–200；src/module/detector/screen.cpp 的 splitScreen、findScreenGradient、warpScreen | 两个 Screen 实例各自计算梯度、筛选大于本路面积阈值的最大凸四边形，再从原图透视变换并锐化后发布 |
| src/module/utils/img_proc.cpp 的 sortCorners、expandQuadrilateral；screen.cpp:264–280 | 按 y 分上下，再按 x 分左右；左上、右上、右下、左下逐一映射至 (0,0)、(1289,0)、(1289,809)、(0,809)。每路独立调整四边，矩阵方向为本路原图 → 本路拉正图 |
| src/module/utils/command_handler.cpp 的 handleClick、get3DPointProcess；configs/screen_registration.xml | 指定坐标点击先把 (x,y,1) 左乘 2×3 配准矩阵，再用 D435i 原图 → 拉正矩阵的逆映射回 D435i 原图像素，随后取对齐深度及彩色内参反投影 |

两台相机所见的黑色外框、发光区域可能分别形成不同梯度边缘。拉正解决各自的透视形变；同一物理平面上，两路实际采用的四角也需物理对应，内部像素才可能一致。新采集这组的实际上下边界系数分别为工业 −0.025/−0.059、D435i −0.042/−0.068。结合原图边界和局部对应点检验其影响。当前证据不能唯一归因为四角误检、镜头畸变或两次曝光间变化，也不能推出末端点击的毫米误差。
