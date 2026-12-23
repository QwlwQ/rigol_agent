"""Synthetic geometry checks only; these are not physical calibration results."""
import numpy as np
import pytest

from scripts.vision.diagnose_d435i_target import target_geometry, validate_location


@pytest.fixture
def scene():
    intrinsics = dict(width=1280, height=720, k=[900, 0, 640, 0, 900, 360, 0, 0, 1], d=[0] * 5)
    found = dict(found=True, confidence=.95, bbox_xyxy_px=[400, 400, 500, 480],
                 click_xy_px=[450, 440], screen_quad_px=[[200, 200], [1000, 200], [1000, 600], [200, 600]])
    u, v = np.meshgrid(np.arange(150, 1151, 4), np.arange(130, 631, 4))
    rays = np.column_stack([(u.ravel() - 640) / 900, (v.ravel() - 360) / 900, np.ones(u.size)])
    normal = np.array([.10, -.05, 1]); normal /= np.linalg.norm(normal)
    points = rays * (.5 / (rays @ normal))[:, None]
    return points, intrinsics, found, normal, np.column_stack([u.ravel(), v.ravel()])


def test_direct_rgb_ray_and_color_cloud_recover_known_tilted_plane(scene):
    points, info, found, normal, _ = scene
    result = target_geometry(points, info, found)
    ray = np.array([(450-640)/900, (440-360)/900, 1])
    expected = ray * .5 / (ray @ normal)
    assert np.linalg.norm(np.array(result['camera_xyz_m']) - expected) < .00003
    np.testing.assert_allclose(result['normal_camera'], normal, atol=1e-8)
    assert result['plane_rms_m'] < 1e-8


def test_rejects_click_outside_model_box(scene):
    _, _, found, _, _ = scene
    found['click_xy_px'] = [640, 360]
    with pytest.raises(ValueError, match='越界'):
        validate_location(found, (1280, 720))


def test_missing_target_depth_does_not_borrow_faraway_depth(scene):
    points, info, found, _, uv = scene
    far = np.max(abs(uv - found['click_xy_px']), axis=1) > 12
    with pytest.raises(ValueError, match='不足3个'):
        target_geometry(points[far], info, found)


def test_depth_discontinuity_cancels_geometry(scene):
    points, info, found, _, uv = scene
    ids = np.flatnonzero(np.max(abs(uv - found['click_xy_px']), axis=1) <= 7.5)
    points[ids[:len(ids)//2]] *= 1.1
    with pytest.raises(ValueError, match='深度变化'):
        target_geometry(points, info, found)


def test_unknown_sdk_distortion_is_not_silently_approximated(scene):
    points, info, found, _, _ = scene
    info['d'][0] = .02
    with pytest.raises(ValueError, match='畸变'):
        target_geometry(points, info, found)


def test_out_of_frame_screen_outline_rejected(scene):
    _, _, found, _, _ = scene
    found['screen_quad_px'][0] = [-1, 200]
    with pytest.raises(ValueError, match='四边形'):
        validate_location(found, (1280, 720))


def test_sparse_scene_cloud_still_uses_requested_pixel_ray():
    info = dict(width=1280, height=720, k=[900, 0, 640, 0, 900, 360, 0, 0, 1], d=[0]*5)
    found = dict(found=True, confidence=.95, bbox_xyxy_px=[400, 400, 500, 480],
                 click_xy_px=[450, 440], screen_quad_px=[[200, 200], [1000, 200], [1000, 600], [200, 600]])
    u, v = np.meshgrid(450+np.arange(-40, 41)*5.6, 440+np.arange(-40, 41)*5.6)
    xyz = .3*np.column_stack([(u.ravel()-640)/900, (v.ravel()-360)/900, np.ones(u.size)])
    result = target_geometry(xyz, info, found)
    assert result['depth_samples'] == 9
    np.testing.assert_allclose(result['camera_xyz_m'], .3*np.array([(450-640)/900, (440-360)/900, 1]))
