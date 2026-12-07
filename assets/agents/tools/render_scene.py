"""Render the greyscale frames of the Agents scene: an orb-shaped pet at a desk in front of a computer.

    blender -b --factory-startup --python-exit-code 1 --python render_scene.py -- <out-dir> [state ...]

Writes <out-dir>/working_NN.png, idle_00.png and blocked_00.png. halftone.py turns those into the 1-bit assets.
"""

import math
import random
import sys

import bpy
from mathutils import Vector

OUT, *ONLY = sys.argv[sys.argv.index("--") + 1 :]

SCENE_W, SCENE_H = 480, 208  # px on the panel
SUPERSAMPLE = 2
SAMPLES = 64
WORK_FRAMES = 12

CAM_POS, CAM_TARGET, CAM_LENS = (0.1, -6.0, 1.3), (0.1, 0.0, 0.5), 58

ORB_R = 0.5
ORB_POS = (-0.8, 0.0, ORB_R + 0.07)
FACE_YAW = math.radians(-60)  # 0 looks along +x (at the monitor), -90 at the camera
EYE_YAW, EYE_LIFT = math.radians(15), 0.1
EYE_SIZE = (0.04, 0.04, 0.11)
RING_GLOW, EYE_GLOW = 2.5, 12.0

MONITOR_POS, MONITOR_YAW = (1.0, 0.3, 0.0), math.radians(-38)
MONITOR_SIZE = (1.05, 0.7, 0.82)  # width, depth, height
SCREEN_SIZE = (0.86, 0.62)
SCREEN_GLOW, CODE_GLOW, SCREEN_LIGHT = 0.04, 5.0, 30.0
CODE_LINES, CODE_COLS = 9, 24
KEYBOARD_POS = (0.2, -0.5, 0.0)
KEY_COLS, KEY_ROWS, KEY_PITCH = 13, 4, 0.068
KEYS_LIT = 3

RNG = random.Random(7)


def look_at(obj, target):
    obj.rotation_euler = (Vector(target) - obj.location).to_track_quat("-Z", "Y").to_euler()


def emission(name, strength):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out, em = nt.nodes.new("ShaderNodeOutputMaterial"), nt.nodes.new("ShaderNodeEmission")
    em.inputs["Strength"].default_value = strength
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    return mat


def surface(name, value, roughness):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (value, value, value, 1)
    bsdf.inputs["Roughness"].default_value = roughness
    return mat


def box(name, size, location, mat, parent=None, camera_only=False):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.object
    obj.name, obj.scale, obj.parent = name, size, parent
    obj.data.materials.append(mat)
    if camera_only:  # glowing details must not light the room, or still areas would flicker between frames
        obj.visible_diffuse = obj.visible_glossy = obj.visible_shadow = False
    return obj


def ball(name, radius, location, mat, scale=(1, 1, 1), parent=None):
    bpy.ops.mesh.primitive_uv_sphere_add(radius=radius, location=location, segments=64, ring_count=32)
    obj = bpy.context.object
    obj.name, obj.scale, obj.parent = name, scale, parent
    obj.data.materials.append(mat)
    for p in obj.data.polygons:
        p.use_smooth = True
    return obj


def light(name, kind, energy, location, target, size=1.0, spot=None):
    data = bpy.data.lights.new(name, kind)
    data.energy = energy
    if kind == "AREA":
        data.size = size
    if spot:
        data.spot_size, data.spot_blend = spot, 0.6
    obj = bpy.data.objects.new(name, data)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)
    look_at(obj, target)
    return obj


def setup():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = SAMPLES
    scene.cycles.use_denoising = True
    scene.cycles.seed = 1
    scene.render.resolution_x, scene.render.resolution_y = SCENE_W * SUPERSAMPLE, SCENE_H * SUPERSAMPLE
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "BW"
    scene.view_settings.view_transform = "Standard"
    world = bpy.data.worlds.new("w")
    world.use_nodes = True
    next(n for n in world.node_tree.nodes if n.type == "BACKGROUND").inputs[0].default_value = (0, 0, 0, 1)
    scene.world = world
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    cam.data.lens = CAM_LENS
    cam.location = CAM_POS
    scene.collection.objects.link(cam)
    look_at(cam, CAM_TARGET)
    scene.camera = cam
    return scene


def room():
    desk = box("desk", (12, 3.2, 0.1), (0, 0.2, -0.05), surface("desk", 0.16, 0.35))
    wall = box("wall", (14, 0.1, 8), (0, 2.6, 2), surface("wall", 0.5, 0.9))
    # a pool of light on the wall behind the desk, and a rim light that outlines the pet and the monitor
    light("wall", "SPOT", 260, (-0.6, -0.5, 3.4), (-0.3, 2.6, 0.9), spot=math.radians(52))
    light("rim", "AREA", 110, (-2.6, 2.0, 2.6), (-0.4, 0, 0.5), size=1.5)
    light("fill", "AREA", 14, (-1.5, -4, 1.5), (0, 0, 0.5), size=3)
    return desk, wall


def pet():
    c = Vector(ORB_POS)
    face = Vector((math.cos(FACE_YAW), math.sin(FACE_YAW), 0))
    ball("orb", ORB_R, c, surface("orb", 0.02, 0.12))
    bpy.ops.mesh.primitive_torus_add(major_radius=0.34, minor_radius=0.09, location=(c.x, c.y, 0.05))
    cushion = bpy.context.object
    cushion.scale.z = 0.7
    cushion.data.materials.append(surface("cushion", 0.5, 0.8))
    for p in cushion.data.polygons:
        p.use_smooth = True

    # The halo: a ring around the face whose glow travels round it.
    ring_mat = emission("ring", RING_GLOW)
    nt = ring_mat.node_tree
    spinner = bpy.data.objects.new("ring_spin", None)
    bpy.context.scene.collection.objects.link(spinner)
    coord, grad, ramp = (nt.nodes.new(t) for t in ("ShaderNodeTexCoord", "ShaderNodeTexGradient", "ShaderNodeValToRGB"))
    coord.object, grad.gradient_type = spinner, "RADIAL"
    el = ramp.color_ramp.elements
    el[0].position, el[0].color = 0.0, (0.03, 0.03, 0.03, 1)
    el[1].position, el[1].color = 1.0, (0.03, 0.03, 0.03, 1)
    for pos, v in ((0.25, 0.1), (0.55, 1.0), (0.85, 0.1)):
        e = el.new(pos)
        e.color = (v, v, v, 1)
    em = next(n for n in nt.nodes if n.type == "EMISSION")
    nt.links.new(coord.outputs["Object"], grad.inputs["Vector"])
    nt.links.new(grad.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], em.inputs["Color"])
    bpy.ops.mesh.primitive_torus_add(
        major_radius=ORB_R * 1.02, minor_radius=0.05, major_segments=96, location=c + face * 0.06
    )
    ring = bpy.context.object
    ring.rotation_euler = face.to_track_quat("Z", "Y").to_euler()
    ring.data.materials.append(ring_mat)
    ring.visible_diffuse = ring.visible_shadow = False
    for p in ring.data.polygons:
        p.use_smooth = True
    spinner.parent = ring

    eye_mat = emission("eye", EYE_GLOW)
    eyes = []
    for side in (-1, 1):
        yaw = FACE_YAW + side * EYE_YAW
        d = Vector((math.cos(yaw), math.sin(yaw), EYE_LIFT)).normalized()
        eye = ball("eye", 1, c + d * ORB_R * 0.99, eye_mat, scale=EYE_SIZE)
        eye.visible_diffuse = eye.visible_shadow = False
        eyes.append(eye)
    return spinner, eyes, em


def computer():
    w, d, h = MONITOR_SIZE
    root = bpy.data.objects.new("monitor", None)
    root.location, root.rotation_euler = MONITOR_POS, (0, 0, MONITOR_YAW)
    bpy.context.scene.collection.objects.link(root)
    shell = surface("shell", 0.55, 0.6)
    box("stand", (0.5, 0.4, 0.14), (0, 0, 0.07), shell, root)
    box("body", (w, d, h), (0, 0, 0.14 + h / 2), shell, root)
    sw, sh = SCREEN_SIZE
    front, mid = -d / 2 - 0.004, 0.14 + h / 2 + 0.02
    screen_mat = emission("screen", SCREEN_GLOW)
    box("screen", (sw, 0.004, sh), (0, front, mid), screen_mat, root, camera_only=True)
    code_mat = emission("code", CODE_GLOW)
    # Code as rows of token bars, in the order they are typed.
    tokens, cw, lh = [], sw * 0.86 / CODE_COLS, sh * 0.86 / CODE_LINES
    indent = 0
    for line in range(CODE_LINES):
        indent = max(0, min(3, indent + RNG.choice((-1, 0, 0, 1))))
        col = indent * 2
        while col < CODE_COLS - 2:
            n = RNG.randint(2, 6)
            if col + n > CODE_COLS or (col > indent * 2 + 4 and RNG.random() < 0.35):
                break
            x = -sw * 0.43 + (col + n / 2) * cw
            z = mid + sh * 0.43 - (line + 0.5) * lh
            tokens.append(box("tok", (n * cw - 0.012, 0.004, lh * 0.42), (x, front - 0.004, z), code_mat, root, True))
            col += n + 1
    # Shown instead of the code when an agent is blocked.
    alert = [
        box("bang", (0.09, 0.004, 0.3), (0, front - 0.004, mid + 0.07), code_mat, root, True),
        box("bang", (0.09, 0.004, 0.09), (0, front - 0.004, mid - 0.2), code_mat, root, True),
    ]
    led = box("led", (0.03, 0.004, 0.03), (w / 2 - 0.08, -d / 2 - 0.004, 0.14 + 0.05), emission("led", 8), root, True)
    glow = bpy.data.lights.new("glow", "AREA")
    glow.shape, glow.size, glow.size_y, glow.energy = "RECTANGLE", sw, sh, SCREEN_LIGHT
    glow_obj = bpy.data.objects.new("glow", glow)
    glow_obj.parent, glow_obj.location, glow_obj.rotation_euler = root, (0, front - 0.02, mid), (math.pi / 2, 0, 0)
    bpy.context.scene.collection.objects.link(glow_obj)
    glow_obj.visible_camera = False

    kb = bpy.data.objects.new("keyboard", None)
    kb.location, kb.rotation_euler = KEYBOARD_POS, (0, 0, MONITOR_YAW)
    bpy.context.scene.collection.objects.link(kb)
    box(
        "kb",
        (KEY_COLS * KEY_PITCH + 0.04, KEY_ROWS * KEY_PITCH + 0.04, 0.04),
        (0, 0, 0.02),
        surface("kb", 0.3, 0.5),
        kb,
    )
    key_mat, lit_mat = surface("key", 0.6, 0.5), emission("key_lit", 6)
    keys = []
    for r in range(KEY_ROWS):
        for c in range(KEY_COLS):
            x, y = (c - (KEY_COLS - 1) / 2) * KEY_PITCH, (r - (KEY_ROWS - 1) / 2) * KEY_PITCH
            keys.append(box("key", (KEY_PITCH * 0.78, KEY_PITCH * 0.78, 0.03), (x, y, 0.05), key_mat, kb))
    return tokens, alert, led, glow, screen_mat, keys, key_mat, lit_mat


def show(objs, visible):
    for o in objs:
        o.hide_render = not visible


def render(scene, name):
    scene.render.filepath = f"{OUT}/{name}.png"
    bpy.ops.render.render(write_still=True)


scene = setup()
room()
spinner, eyes, ring_em = pet()
tokens, alert, led, glow, screen_mat, keys, key_mat, lit_mat = computer()
screen_em = next(n for n in screen_mat.node_tree.nodes if n.type == "EMISSION")

FRAME_ONLY = [int(a) for a in ONLY if a.isdigit()]  # for test renders: working frame numbers

if not ONLY or "working" in ONLY:
    show(alert, False)
    show([led], False)
    blink_frame = WORK_FRAMES - 4
    for f in range(WORK_FRAMES):
        if FRAME_ONLY and f not in FRAME_ONLY:
            RNG.sample(range(len(keys)), KEYS_LIT)  # keep the key sequence the same as in a full run
            continue
        spinner.rotation_euler = (0, 0, -2 * math.pi * f / WORK_FRAMES)
        shown = round(len(tokens) * (f + 1) / WORK_FRAMES)
        for i, t in enumerate(tokens):
            t.hide_render = i >= shown
        lit = RNG.sample(range(len(keys)), KEYS_LIT)
        for i, k in enumerate(keys):
            k.data.materials[0] = lit_mat if i in lit else key_mat
            k.visible_diffuse = k.visible_glossy = i not in lit
        for e in eyes:
            e.scale = (EYE_SIZE[0], EYE_SIZE[1], EYE_SIZE[2] * (0.2 if f == blink_frame else 1))
        render(scene, f"working_{f:02d}")

for k in keys:
    k.data.materials[0] = key_mat
    k.visible_diffuse = k.visible_glossy = True
spinner.rotation_euler = (0, 0, math.radians(100))

if not ONLY or "blocked" in ONLY:
    show(tokens, False)
    show(alert, True)
    show([led], False)
    for e in eyes:  # wide round eyes
        e.scale = (0.065, 0.065, 0.065)
    render(scene, "blocked_00")

if not ONLY or "idle" in ONLY:
    show(tokens, False)
    show(alert, False)
    show([led], True)
    glow.energy = 0
    screen_em.inputs["Strength"].default_value = 0.01
    ring_em.inputs["Strength"].default_value = RING_GLOW * 0.5
    for e in eyes:  # asleep: closed eyes
        e.scale = (EYE_SIZE[2] * 0.7, EYE_SIZE[1], EYE_SIZE[0] * 0.45)
    render(scene, "idle_00")
