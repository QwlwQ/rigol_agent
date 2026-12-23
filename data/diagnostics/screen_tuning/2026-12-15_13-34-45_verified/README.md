# 2026-12-15 工业相机屏幕分割调参记录

当前已通过视觉端原有 ROS 参数/保存接口应用并保存：二值化阈值 72、高斯核 7、最小面积 78814、Sobel 核 3。Qt 已刷新到相同数值。未修改视觉算法、深度相机参数、透视边界、配准矩阵或机械臂配置。

## 实测与限制

- 初始实时参数为 61 / 15 / 78814 / 3，首次采样 47 次全部失败。
- 试验中 72 / 7 出现过 35/38 次成功，但保存后独立采样为 25/68 次成功。因此仅靠这组参数尚未稳定解决，不能按较好的一轮宣称成功率超过 90%。
- 正式 `/vision_srv/camera/rgb_screen` 恢复了 1290×810 图像发布，样本为 `rgb_screen_*.png`；失败帧仍存在。
- `rgb_grad_bin_2.png` 的失败轮廓检查：屏幕范围的边缘轮廓 boundingRect=(191,287,751,486)，实际轮廓面积仅 8425 px²，近似结果为 8 个顶点且不凸；左侧存在断边。程序要求面积不小于 78814 且为凸四边形，因此拒绝。UI 最大区域面积 0 表示没有通过筛选的四边形，不是屏幕物理面积为零。
- 同一失败二值图用 RETR_LIST 离线复核也没有找到合格四边形；不能将原因仅归为 RETR_EXTERNAL，单改轮廓检索模式也不够。

## 来源

正式实现：`/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/module/detector/screen.cpp` 中 `Screen::findScreenGradient()`。
当前配置：`/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/configs/mv_screen_detect_config.xml`，运行程序编译时的 SOURCE_PATH 指向此源码目录。原磁盘配置备份在 `../2026-12-15_13-22-45_before/mv_screen_detect_config.original.xml`，原实时参数保存在该目录的 `capture.json`。

下一步应在原图和二值图上验证小范围断边补全或更稳健的四边形拟合，并确认没有错误连接到机壳；本次没有擅自替换正式检测算法。参数稳定性与当前光照、反光和原图噪声有关，需要多帧验证。
