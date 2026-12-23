#!/usr/bin/python3 -s
"""Measure MindVision → D435i color registration on the two published rectified images."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2] / "data/diagnostics/stereo_registration"
SIZE = (1290, 810)
NAMES = ("rgb_screen.png", "rgbd_screen.png")
REGIONS = {"center": (430, 270, 430, 270), "left": (0, 270, 430, 270),
           "right": (860, 270, 430, 270), "top": (430, 0, 430, 270),
           "bottom": (80, 675, 640, 135)}


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def read_json(path):
    return json.loads(path.read_text())


def save_image(path, img):
    if not cv2.imwrite(str(path), img):
        raise ValueError(f"图像保存失败 {path}")


def inputs(directory):
    images, hashes = [], {}
    for name in NAMES:
        source = directory / name
        data = source.read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError(f"{source} 应为原始 PNG")
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None or img.shape[1::-1] != SIZE:
            raise ValueError(f"{source} 应为 1290×810，禁止缩放输入")
        images.append(img)
        hashes[name] = hashlib.sha256(data).hexdigest()
    return images, hashes


def prepare(args, directory):
    if directory.exists():
        raise ValueError(f"实验已存在 {directory}，请使用新的 ID")
    directory.parent.mkdir(parents=True, exist_ok=True)
    meta = read_json(args.metadata) if args.metadata else {}
    with TemporaryDirectory(dir=directory.parent) as temp:
        stage = Path(temp) / "pair"
        stage.mkdir()
        if args.command == "capture":
            from screen_capture import capture
            warnings, robot = [], {}
            frames, params, stamps = capture(args.timeout, warnings, max_skew_ms=args.max_skew_ms, robot=robot)
            for key, img in frames.items():
                img.save(stage / (key + ".png"))
            meta.update(source="ROS vision_srv", frames=stamps, robot=robot, crop_parameters=params,
                        warnings=warnings, timestamp_basis="ROS publication; no exposure synchronization",
                        max_skew_ms=args.max_skew_ms)
        else:
            for name in (*NAMES, "rgb_cam_raw.png", "rgbd_cam_raw.png"):
                path = args.pair / name
                if name in NAMES or path.exists():
                    shutil.copyfile(path, stage / name)
            meta.update(source=str(args.pair.resolve()))
        _, hashes = inputs(stage)
        for key in ("scope_pose", "scope_position", "piper_pose_id", "stage", "robot", "frames",
                    "raw_corners", "warp_corners", "raw_to_rect", "timestamp_basis"):
            meta.setdefault(key, None)
        meta.update(experiment_id=args.id, sha256=hashes,
                    raw_images=[p.name for p in sorted(stage.glob("*_raw.png"))])
        save_json(stage / "experiment.json", meta)
        stage.rename(directory)


def overlays(imgs, args, out):
    out.mkdir(parents=True, exist_ok=True)
    a, b = imgs
    save_image(out / "overlay_50.png", cv2.addWeighted(a, .5, b, .5, 0))
    blend = cv2.addWeighted(a, args.alpha, b, 1 - args.alpha, 0)
    save_image(out / "overlay_alpha.png", blend)
    edge = []
    for name, img in zip(("industrial", "d435"), imgs):
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        e = cv2.Canny(gray, *args.canny)
        save_image(out / f"{name}_gray.png", gray)
        save_image(out / f"{name}_edge.png", e)
        edge.append(e)
    # Industrial magenta, D435 green, matching edges white.
    save_image(out / "edges.png", cv2.merge([edge[0], edge[1], edge[0]]))
    regions = dict(REGIONS)
    if args.roi:
        regions["custom"] = args.roi
    for name, (x, y, w, h) in regions.items():
        if min(x,y) < 0 or min(w,h) < 1 or x+w > SIZE[0] or y+h > SIZE[1]:
            raise ValueError("ROI 超出图像")
        compare = np.hstack([img[y:y+h, x:x+w] for img in (a,b,blend)])
        save_image(out / f"zoom_{name}.png", cv2.resize(compare, None, fx=2, fy=2,
                                                          interpolation=cv2.INTER_NEAREST))
    save_json(out / "settings.json", dict(alpha=args.alpha, canny=args.canny, regions=regions))


def replay_geometry(directory, metadata, out):
    """Show what saved raw frames imply; their exposure IDs are unavailable."""
    from screen_geometry import screen_geometry
    report = {}
    params = metadata.get("crop_parameters") or {}
    out.mkdir(parents=True, exist_ok=True)
    for view in ("rgb", "rgbd"):
        raw = directory / (view + "_cam_raw.png")
        detect = params.get(view + "_screen_param")
        warp = params.get(view + "_screen_reproject_param")
        if not (raw.is_file() and detect and warp):
            report[view] = {"status": "missing raw frame or live crop parameters"}
            continue
        img = cv2.imread(str(raw))
        try:
            corners, quad, H, _ = screen_geometry(img, detect, warp)
        except (ValueError, cv2.error) as exc:
            report[view] = {"status": str(exc)}
            continue
        report[view] = dict(status="offline replay; not the published frame's internal matrix",
                            corner_order=["TL", "TR", "BR", "BL"], raw_corners=corners.tolist(),
                            warp_corners=quad.tolist(), raw_to_rect=H.tolist())
        for points, color in ((corners,(0,200,255)), (quad,(255,255,0))):
            cv2.polylines(img,[np.rint(points).astype(np.int32)],True,color,2)
        save_image(out/(view + "_raw_boundaries.png"),img)
    save_json(out/"geometry_replay.json",report)


def validate(doc, hashes, exp):
    if doc["sha256"] != hashes or doc["experiment_id"] != exp:
        raise ValueError("标注与本实验图像不匹配")
    seen = set()
    used = {key: set() for key in ("industrial", "d435")}
    for p in doc["points"]:
        ident = p["point_id"]
        if not re.fullmatch(r"P[1-9]\d*", ident) or ident in seen or p["role"] not in ("fit", "validation"):
            raise ValueError(f"无效或重复 ID/分组 {ident}")
        seen.add(ident)
        for key in used:
            xy = np.asarray(p[key], dtype=float)
            if xy.shape != (2,) or not np.isfinite(xy).all() or (xy < 0).any() or (xy >= SIZE).any():
                raise ValueError(f"{ident}: 坐标越界")
            if tuple(xy) in used[key]:
                raise ValueError(f"{ident}: 重复标注同一位置")
            used[key].add(tuple(xy))


def metrics(delta):
    x, y = delta.T
    err = np.linalg.norm(delta, axis=1)
    return dict(n=len(x), mean_px=err.mean(), rms_px=np.sqrt(np.mean(err**2)), max_px=err.max(),
                mean_dx=x.mean(), mean_dy=y.mean(), std_dx=x.std(), std_dy=y.std(),
                negative_dx=int(sum(x < 0)), negative_dy=int(sum(y < 0)))


def best_shift(y, dest):
    # Exact least-squares fit for max(0, y+b), including points clipped at the top.
    breaks = np.unique(np.r_[-SIZE[1], -y, SIZE[1]])
    candidates = list(breaks)
    for low, high in zip(breaks[:-1], breaks[1:]):
        active = y + (low+high)/2 > 0
        if active.any():
            candidates.append(np.clip((dest-y)[active].mean(), low, high))
    return float(min(candidates, key=lambda b: np.square(np.maximum(0, y+b)-dest).sum()))


def analyze(images, doc, args, out):
    pts = doc["points"]
    if not pts:
        raise ValueError("请先标注对应点")
    src, dst = [np.array([p[k] for p in pts], np.float64) for k in ("industrial","d435")]
    fit = np.array([p["role"] == "fit" for p in pts])
    val = ~fit
    delta = src - dst
    summary = dict(experiment=args.id, sha256=doc["sha256"], provenance=doc.get("provenance"),
                   fit_ids=[p["point_id"] for p in pts if p["role"]=="fit"],
                   validation_ids=[p["point_id"] for p in pts if p["role"]=="validation"],
                   identity_all=metrics(delta), regions={}, validation={}, ransac_px=args.ransac,
                   arrow_scale=args.arrow_scale, H=None, homography_status="requires 4 non-collinear fit points and validation points")
    x,y = src.T
    edge = (x < 258)|(x >= 1032)|(y < 162)|(y >= 648)
    for name,mask in dict(left=x<430,right=x>=860,top=y<270,bottom=y>=540,
                          interior=~edge,edge=edge).items():
        summary["regions"][name] = metrics(delta[mask]) if mask.any() else None
    predictions = {"identity":src, "y_minus_15": np.column_stack((x, np.maximum(0,y-15)))}
    from screen_geometry import REGISTRATION_XML, read_screen_affine
    if REGISTRATION_XML.is_file():
        affine = read_screen_affine()
        predictions["vision_affine"] = np.c_[src, np.ones(len(src))] @ affine.T
        summary["vision_affine"] = affine.tolist()
    if fit.any():
        b = best_shift(y[fit], dst[fit,1])
        summary["fit_y_offset_px"] = b
        predictions["fitted_y"] = np.column_stack((x,np.maximum(0,y+b)))
    inlier = {}
    if args.homography and sum(fit)>=4 and val.any():
        cv2.setRNGSeed(0)
        H,mask = cv2.findHomography(src[fit],dst[fit],cv2.RANSAC,args.ransac)
        if H is not None and mask is not None and mask.sum()>=4 and np.isfinite(H).all() and np.linalg.matrix_rank(H)==3:
            q = np.c_[src,np.ones(len(src))]@H.T
            if np.min(np.abs(q[:,2])) > 1e-9:
                predictions["homography"] = q[:,:2]/q[:,2,None]
                inlier = dict(zip(np.flatnonzero(fit), mask.ravel().astype(bool)))
                summary.update(H=H.tolist(),fit_inliers=int(mask.sum()),fit_inlier_ratio=float(mask.mean()),
                               homography_status="fitted")
        if summary["H"] is None:
            summary["homography_status"]="degenerate fit"
    if not args.homography:
        summary["homography_status"]="disabled"
    if args.reference:
        reference = read_json(args.root/"results"/args.reference/"statistics.json")
        if any(reference["sha256"][k] == doc["sha256"][k] for k in NAMES):
            raise ValueError("跨组验证需要独立采集的两张图")
        if reference["H"] is None or "fit_y_offset_px" not in reference:
            raise ValueError("参照组须先执行 analyze --homography")
        previous_H = np.asarray(reference["H"], dtype=float)
        q = np.c_[src, np.ones(len(src))] @ previous_H.T
        if not np.isfinite(q).all() or np.min(np.abs(q[:,2])) < 1e-9:
            raise ValueError("参照矩阵无法投影本组坐标")
        predictions["reference_H"] = q[:,:2]/q[:,2,None]
        shift = reference["fit_y_offset_px"]
        predictions["reference_y"] = np.column_stack((x, np.maximum(0, y+shift)))
        summary["reference"] = dict(id=args.reference, sha256=reference["sha256"],
                                    H=reference["H"], fit_y_offset_px=shift)
    if val.any():
        summary["validation"]={k:metrics((pr-dst)[val]) for k,pr in predictions.items()}
    out.mkdir(parents=True,exist_ok=True)
    rows=[]
    vector=images[0].copy()
    patches=[]
    for i,p in enumerate(pts):
        row=dict(point_id=p["point_id"],role=p["role"],description=p.get("description",""),
                 x_I=x[i],y_I=y[i],x_D=dst[i,0],y_D=dst[i,1],fit_inlier=inlier.get(i,""))
        for name,pr in predictions.items():
            d=pr[i]-dst[i]
            row.update({name+"_dx":d[0],name+"_dy":d[1],name+"_error":np.linalg.norm(d)})
        row["add_x_after_y_minus_15"] = -row["y_minus_15_dx"]
        row["add_y_after_y_minus_15"] = -row["y_minus_15_dy"]
        if "vision_affine" in predictions:
            row["add_x_after_affine"] = -row["vision_affine_dx"]
            row["add_y_after_affine"] = -row["vision_affine_dy"]
        if "homography" in predictions:
            row["H_outlier"] = row["homography_error"] > args.ransac
        if args.screen_mm:
            mm=delta[i]*np.array(args.screen_mm)/SIZE
            row.update(dx_mm=mm[0],dy_mm=mm[1],error_mm=np.linalg.norm(mm))
        rows.append(row)
        start=tuple(np.rint(src[i]).astype(int))
        end=tuple(np.rint(src[i]+args.arrow_scale*delta[i]).astype(int))
        cv2.arrowedLine(vector,start,end,(0,180,255),2,cv2.LINE_AA,tipLength=.18)
        cv2.circle(vector,start,3,(255,255,0),-1)
        cv2.putText(vector,p["point_id"],start,cv2.FONT_HERSHEY_SIMPLEX,.5,(255,255,255),1,cv2.LINE_AA)
        pair = []
        for image, center in zip(images, (src[i], dst[i])):
            tile = cv2.getRectSubPix(image, (75,45), tuple(center))
            tile = cv2.resize(tile, (150,90), interpolation=cv2.INTER_NEAREST)
            cv2.drawMarker(tile,(75,45),(255,0,255),cv2.MARKER_CROSS,9,1)
            pair.append(tile)
        tile = np.hstack(pair)
        cv2.putText(tile,p["point_id"]+" "+p["role"],(2,15),0,.45,(0,255,255),1)
        patches.append(tile)
    with (out/"points.csv").open("w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary["effective_screen_mm"]=args.screen_mm
    save_json(out/"statistics.json",summary)
    save_image(out/"identity_vectors.png",vector)
    while len(patches)%3:
        patches.append(np.zeros_like(patches[0]))
    save_image(out/"landmark_pairs.png",np.vstack([np.hstack(patches[i:i+3]) for i in range(0,len(patches),3)]))
    report=["# "+args.id, "",str(doc.get("provenance","")),"",
            "误差为预测的 D435i 位置减去标注的 D435i 位置。图中箭头从工业图标注处起，沿 I−D，倍率 "+str(args.arrow_scale)+"。单位 px。",
            "", "| 独立验证方法 | 点数 | mean | RMS | max | 平均 dx | 平均 dy |","|---|---:|---:|---:|---:|---:|---:|"]
    for k,m in summary["validation"].items():
        report.append(f"| {k} | {m['n']} | {m['mean_px']:.2f} | {m['rms_px']:.2f} | {m['max_px']:.2f} | {m['mean_dx']:.2f} | {m['mean_dy']:.2f} |")
    for name,m in summary["regions"].items():
        report.append(f"\n{name}："+(f"{m['n']} 点，RMS {m['rms_px']:.2f} px，平均 (dx,dy)=({m['mean_dx']:.2f},{m['mean_dy']:.2f})" if m else "无样本"))
    if "homography" in summary["validation"]:
        change=summary["validation"]["identity"]["rms_px"]-summary["validation"]["homography"]["rms_px"]
        report.append(f"\n本组留出点 H 相对 identity 的 RMS 降幅 {change:.2f} px（负值表示变差）。")
        report.append(f"\nRANSAC 阈值 {args.ransac:g} px，拟合内点 {summary['fit_inliers']}/{int(sum(fit))}。逐点残差、内点及超阈标记见 points.csv。")
    elif args.homography:
        report.append(f"\n单应矩阵拟合状态：{summary['homography_status']}")
    if fit.any():
        report.append(f"\n仅用拟合点估计的固定 Y 位移为 {b:.2f} px。")
    if args.reference:
        report.append(f"\nreference_H 和 reference_y 固定采用 {args.reference} 的拟合参数。")
    has_affine = "vision_affine" in predictions
    baseline = "视觉端 XML 仿射配准" if has_affine else "旧版 y−15 基线"
    suffix = "affine" if has_affine else "y_minus_15"
    report.extend(["", "## 本图逐点修正量", "",
                   f"以下为 D435i 标注位置减去{baseline}的预测位置。正 X 向右，正 Y 向下，单位 px。只描述本组特征点。",
                   "", "| 点 | 特征 | 分组 | 追加 Δx | 追加 Δy |", "|---|---|---|---:|---:|"])
    for row in rows:
        label = str(row["description"]).replace("|", "／").replace("\n", " ")
        dx, dy = row["add_x_after_"+suffix], row["add_y_after_"+suffix]
        report.append(f"| {row['point_id']} | {label} | {row['role']} | {dx:+.2f} | {dy:+.2f} |")
    report.append("\n各方法共用同一组留出点。单组结果仅描述本姿态，边界物理含义仍需查看原图和边角附近特征。")
    (out/"report.md").write_text("\n".join(report)+"\n")
    print(out/"report.md")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["import","capture","overlay","annotate","analyze"])
    parser.add_argument("--id", required=True)
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--pair",type=Path,help="目录内含 rgb_screen.png 和 rgbd_screen.png")
    parser.add_argument("--metadata",type=Path,help="输入实验元数据 JSON")
    parser.add_argument("--alpha",type=float,default=.5)
    parser.add_argument("--canny",type=int,nargs=2,default=[50,150])
    parser.add_argument("--roi",type=int,nargs=4,metavar=("X","Y","W","H"))
    parser.add_argument("--timeout",type=float,default=10)
    parser.add_argument("--max-skew-ms",type=float,default=80)
    parser.add_argument("--homography",action="store_true")
    parser.add_argument("--reference",help="另一个实验 ID，将其已拟合的 H 和 Y 偏移冻结后评估")
    parser.add_argument("--ransac",type=float,default=3)
    parser.add_argument("--arrow-scale",type=float,default=2)
    parser.add_argument("--screen-mm",type=float,nargs=2)
    args=parser.parse_args()
    if (not re.fullmatch(r"[A-Za-z0-9_-]+",args.id) or not 0<=args.alpha<=1
            or not 0<=args.canny[0]<args.canny[1] or not all(math.isfinite(x) and x>0 for x in
            [args.ransac,args.arrow_scale,args.timeout,args.max_skew_ms,*(args.screen_mm or [])])):
        parser.error("检查实验 ID、阈值、范围和正数参数")
    if args.reference and not re.fullmatch(r"[A-Za-z0-9_-]+", args.reference):
        parser.error("参照组 ID 无效")
    if args.command=="import" and not args.pair:
        parser.error("import 需要 --pair")
    directory=args.root/"input"/args.id
    try:
        if args.command in ("capture","import"):
            prepare(args,directory)
        imgs,hashes=inputs(directory)
        metadata=read_json(directory/"experiment.json")
        if hashes!=metadata["sha256"]:
            raise ValueError("输入图像与导入时不一致")
        if args.command in ("capture","import","overlay"):
            overlays(imgs,args,args.root/"overlays"/args.id)
            replay_geometry(directory, metadata, args.root/"results"/args.id)
            print(directory)
            return
        path=args.root/"annotations"/(args.id+".json")
        doc=read_json(path) if path.exists() else dict(experiment_id=args.id,sha256=hashes,
                                                       provenance="operator annotation",points=[])
        validate(doc,hashes,args.id)
        if args.command=="annotate":
            from registration_annotation import annotate
            def save():
                validate(doc,hashes,args.id)
                save_json(path,doc)
            annotate(imgs,doc,save)
        else:
            analyze(imgs,doc,args,args.root/"results"/args.id)
    except (ValueError,KeyError,OSError,RuntimeError,ImportError,cv2.error) as exc:
        parser.exit(1,f"诊断失败：{exc}\n")


if __name__=="__main__":
    main()
