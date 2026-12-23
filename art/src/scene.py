"""Pocket Monitor 3D hero render (Blender bpy, Cycles CPU).
Usage: python3 scene.py OUT.png W H SAMPLES [shot]
shot: 'icon' (device alone, square) — default."""
import sys, math, os
import bpy, addon_utils
from mathutils import Vector

out, W, H, SPP = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
shot = sys.argv[5] if len(sys.argv) > 5 else "icon"
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "renders")  # screen pictures from tex.py

bpy.ops.wm.read_factory_settings(use_empty=True)
try:
    addon_utils.enable("cycles", default_set=True)
except Exception:
    pass
sc = bpy.context.scene
sc.render.engine = "CYCLES"
sc.cycles.device = "CPU"
sc.cycles.samples = SPP
sc.cycles.use_denoising = True
sc.cycles.max_bounces = 10
sc.cycles.transmission_bounces = 10
sc.cycles.glossy_bounces = 6
sc.render.resolution_x, sc.render.resolution_y = W, H
sc.render.film_transparent = False
try:
    sc.view_settings.view_transform = "Standard"
    sc.view_settings.look = "None"
except Exception:
    pass
sc.view_settings.exposure = -0.3
print("engine:", sc.render.engine)


# ---------- materials ----------
def principled(name, **kw):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    for k, v in kw.items():
        if k in b.inputs:
            b.inputs[k].default_value = v
        else:
            print("no input", k)
    return m, b


shell, _ = principled("shell", **{"Base Color": (0.70, 0.92, 1.0, 1), "Transmission Weight": 1.0, "Roughness": 0.02,
                                  "IOR": 1.45, "Coat Weight": 1.0, "Coat Roughness": 0.02})
inner, _ = principled("inner", **{"Base Color": (0.03, 0.30, 0.85, 1), "Roughness": 0.3,
                                  "Subsurface Weight": 0.3, "Coat Weight": 0.6})
bezel, _ = principled("bezel", **{"Base Color": (0.01, 0.02, 0.04, 1), "Roughness": 0.04, "Coat Weight": 1.0})
chrome, _ = principled("chrome", **{"Base Color": (0.92, 0.95, 1.0, 1), "Metallic": 1.0, "Roughness": 0.08})
pearl, _ = principled("pearl", **{"Base Color": (0.95, 0.97, 1.0, 1), "Roughness": 0.15, "Coat Weight": 1.0})
floor_m, _ = principled("floor", **{"Base Color": (0.25, 0.65, 1.0, 1), "Roughness": 0.06, "Coat Weight": 1.0})
bubble_m, _ = principled("bubble", **{"Base Color": (1, 1, 1, 1), "Transmission Weight": 1.0, "Roughness": 0.0,
                                      "IOR": 1.1, "Coat Weight": 1.0, "Thin Film Thickness": 400.0})


def screen_mat(name, img):
    m, b = principled(name, **{"Base Color": (0, 0, 0, 1), "Roughness": 0.03, "Coat Weight": 1.0,
                               "Emission Strength": 3.0})
    nt = m.node_tree
    t = nt.nodes.new("ShaderNodeTexImage")
    t.image = bpy.data.images.load(os.path.join(HERE, img))
    nt.links.new(t.outputs["Color"], b.inputs["Emission Color"])
    return m


top_screen = screen_mat("topscreen", "top.png")
bot_screen = screen_mat("botscreen", "bottom.png")


# ---------- helpers ----------
def box(name, size, loc, mat, bevel):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc)
    o = bpy.context.object
    o.name = name
    o.scale = size
    bpy.ops.object.transform_apply(scale=True)
    md = o.modifiers.new("bevel", "BEVEL")
    md.width, md.segments = bevel, 10
    md.limit_method = "NONE"
    bpy.ops.object.shade_smooth()
    o.data.materials.append(mat)
    return o


def plane(name, w, h, loc, mat):
    bpy.ops.mesh.primitive_plane_add(size=1, location=loc)
    o = bpy.context.object
    o.name = name
    o.scale = (w, h, 1)
    bpy.ops.object.transform_apply(scale=True)
    o.data.materials.append(mat)
    return o


# ---------- device (units ~ cm, XL-like proportions) ----------
BW, BD, BH = 16.0, 9.4, 1.1     # bottom half
TW, TD, TH = 16.0, 9.4, 0.9     # top half
dev = bpy.data.objects.new("device", None); sc.collection.objects.link(dev)

# bottom half: glass shell over a frosted body
b_shell = box("b_shell", (BW, BD, BH), (0, 0, BH / 2), shell, 0.45)
b_body = box("b_body", (BW - 1.4, BD - 1.4, BH - 0.5), (0, 0, BH / 2), inner, 0.3)
b_bez = box("b_bezel", (8.4, 6.6, 0.06), (0, 0.6, BH + 0.01), bezel, 0.25)
b_scr = plane("b_screen", 7.6, 5.7, (0, 0.6, BH + 0.05), bot_screen)
pad = bpy.ops.mesh.primitive_cylinder_add(radius=0.95, depth=0.25, location=(-6.0, 2.4, BH + 0.1))
cp = bpy.context.object; bpy.ops.object.shade_smooth(); cp.data.materials.append(pearl)
md = cp.modifiers.new("b", "BEVEL"); md.width, md.segments = 0.1, 6
for i, (dx, dy) in enumerate([(0, 0.75), (0.75, 0), (0, -0.75), (-0.75, 0)]):
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.33, location=(6.0 + dx, 1.9 + dy, BH + 0.02), segments=32, ring_count=16)
    s = bpy.context.object; s.scale.z = 0.45; bpy.ops.object.shade_smooth(); s.data.materials.append(pearl)
bottom_parts = [o for o in bpy.context.scene.objects if o.type == "MESH"]

# hinge
bpy.ops.mesh.primitive_cylinder_add(radius=0.55, depth=BW - 1.6, location=(0, BD / 2 - 0.05, BH + 0.05), rotation=(0, math.pi / 2, 0))
hinge = bpy.context.object; bpy.ops.object.shade_smooth(); hinge.data.materials.append(chrome)

# top half built flat (lid open = rotate about hinge axis)
lid = bpy.data.objects.new("lid", None); sc.collection.objects.link(lid)
lid.location = (0, BD / 2 - 0.05, BH + 0.05)
t_shell = box("t_shell", (TW, TD, TH), (0, TD / 2, 0), shell, 0.4)
t_body = box("t_body", (TW - 1.4, TD - 1.4, TH - 0.45), (0, TD / 2, 0), inner, 0.25)
t_bez = box("t_bezel", (13.6, 8.0, 0.06), (0, TD / 2 + 0.2, TH / 2 + 0.01), bezel, 0.3)
t_scr = plane("t_screen", 12.6, 7.56, (0, TD / 2 + 0.2, TH / 2 + 0.05), top_screen)
for o in (t_shell, t_body, t_bez, t_scr):
    o.parent = lid
# built lying flat behind the hinge (open 180); tilt up 70 deg -> open ~110, screen facing the viewer
lid.rotation_euler = (math.radians(70), 0, 0)

# ---------- environment ----------
fl = plane("floor", 6000, 6000, (0, 0, 0), floor_m)
world = bpy.data.worlds.new("w"); sc.world = world; world.use_nodes = True
wn = world.node_tree
bg = wn.nodes["Background"]
tc = wn.nodes.new("ShaderNodeTexCoord")
sep = wn.nodes.new("ShaderNodeSeparateXYZ")
ramp = wn.nodes.new("ShaderNodeValToRGB")
wn.links.new(tc.outputs["Generated"], sep.inputs[0])
mr = wn.nodes.new("ShaderNodeMapRange")
mr.inputs["From Min"].default_value, mr.inputs["From Max"].default_value = -1.0, 1.0
wn.links.new(sep.outputs["Z"], mr.inputs["Value"])
wn.links.new(mr.outputs["Result"], ramp.inputs["Fac"])
cr = ramp.color_ramp
cr.elements[0].position, cr.elements[0].color = 0.0, (0.10, 0.45, 0.90, 1)    # below horizon: deep water blue
cr.elements[1].position, cr.elements[1].color = 1.0, (0.10, 0.50, 1.00, 1)    # zenith: saturated sky
e = cr.elements.new(0.5); e.color = (0.85, 0.95, 1.0, 1)                       # bright horizon haze
e = cr.elements.new(0.60); e.color = (0.45, 0.80, 1.0, 1)
wn.links.new(ramp.outputs["Color"], bg.inputs["Color"])
bg.inputs["Strength"].default_value = 1.0

sun = bpy.data.lights.new("sun", "SUN"); sun.energy = 2.0; sun.angle = math.radians(3)
so = bpy.data.objects.new("sun", sun); sc.collection.objects.link(so)
so.rotation_euler = (math.radians(50), 0, math.radians(-35))
key = bpy.data.lights.new("key", "AREA"); key.energy = 1200; key.size = 30; key.color = (0.9, 0.97, 1.0)
ko = bpy.data.objects.new("key", key); sc.collection.objects.link(ko)
ko.location = (-30, -25, 35); ko.rotation_euler = (math.radians(50), 0, math.radians(-50))
rim = bpy.data.lights.new("rim", "AREA"); rim.energy = 4000; rim.size = 20; rim.color = (0.7, 0.9, 1.0)
ro = bpy.data.objects.new("rim", rim); sc.collection.objects.link(ro)
ro.location = (25, 35, 20); ro.rotation_euler = (math.radians(-60), 0, math.radians(150))

streak = bpy.data.lights.new("streak", "AREA"); streak.shape = "RECTANGLE"; streak.size, streak.size_y = 40, 2.5; streak.energy = 4000
sto = bpy.data.objects.new("streak", streak); sc.collection.objects.link(sto)
sto.location = (-5, -20, 30); sto.rotation_euler = (math.radians(30), 0, math.radians(-10))
BUBBLES = [(-13, -9, 7, 1.5), (13, -2, 14, 2.2), (-14, 9, 15, 1.1), (11, -15, 3, 0.9), (-2, -24, 16, 2.4)]
if shot == "hero":
    BUBBLES = [(14, 0, 15, 2.0), (-44, 10, 20, 1.8), (9, -16, 3, 0.9), (-24, -10, 4, 1.3), (20, 14, 6, 1.4)]
for (x, y, z, r) in BUBBLES:
    bpy.ops.mesh.primitive_uv_sphere_add(radius=r, location=(x, y, z), segments=64, ring_count=32)
    o = bpy.context.object; bpy.ops.object.shade_smooth(); o.data.materials.append(bubble_m); o.visible_shadow = False

# ---------- hero extras: PC monitor + a window being dragged onto the 3DS ----------
if shot == "hero":
    mon_screen = screen_mat("desk", "desk.png")
    mon_screen.node_tree.nodes["Principled BSDF"].inputs["Emission Strength"].default_value = 1.5
    mon_frame, _ = principled("monframe", **{"Base Color": (0.92, 0.96, 1.0, 1), "Roughness": 0.08, "Coat Weight": 1.0})
    MX, MY, MZ = -31.0, 26.0, 12.0
    mon = bpy.data.objects.new("monitor", None); sc.collection.objects.link(mon)
    mon.location = (MX, MY, MZ); mon.rotation_euler = (math.radians(90), 0, math.radians(18))
    f = box("mframe", (27, 16, 1.1), (0, 0, 0), mon_frame, 0.8); f.parent = mon
    sp = plane("mscreen", 25.4, 14.3, (0, 0, -0.65), mon_screen); sp.parent = mon; sp.rotation_euler = (math.pi, 0, 0)
    st = box("mstand", (2.6, 1.0, MZ - 7.5), (MX + 0.8, MY + 0.3, (MZ - 7.5) / 2), mon_frame, 0.5)
    bs = box("mbase", (10, 6, 0.5), (MX + 0.8, MY + 0.3, 0.25), mon_frame, 0.3)
    # the dragged window: emissive card + fading ghost copies along the path to the 3DS
    wimg = bpy.data.images.load(os.path.join(HERE, "win.png"))
    def card(alpha, loc, rot, scale):
        m = bpy.data.materials.new("wincard")
        m.use_nodes = True
        nt = m.node_tree; nt.nodes.clear()
        o_ = nt.nodes.new("ShaderNodeOutputMaterial"); em = nt.nodes.new("ShaderNodeEmission")
        tr = nt.nodes.new("ShaderNodeBsdfTransparent"); mx = nt.nodes.new("ShaderNodeMixShader")
        tx = nt.nodes.new("ShaderNodeTexImage"); tx.image = wimg
        mul = nt.nodes.new("ShaderNodeMath"); mul.operation = "MULTIPLY"; mul.inputs[1].default_value = alpha
        nt.links.new(tx.outputs["Color"], em.inputs["Color"]); em.inputs["Strength"].default_value = 1.4
        nt.links.new(tx.outputs["Alpha"], mul.inputs[0]); nt.links.new(mul.outputs[0], mx.inputs["Fac"])
        nt.links.new(tr.outputs[0], mx.inputs[1]); nt.links.new(em.outputs[0], mx.inputs[2])
        nt.links.new(mx.outputs[0], o_.inputs["Surface"])
        p_ = plane("win", 12, 7.8, loc, m); p_.rotation_euler = rot; p_.scale = (scale, scale, 1)
        p_.visible_shadow = False
        return p_
    start, end = Vector((-19.5, 23.0, 8.6)), Vector((-5.5, 4.0, 8.0))
    for t, a in [(0.0, 0.10), (0.3, 0.18), (0.55, 0.32), (0.8, 0.75)]:
        loc = start.lerp(end, t)
        card(a, loc, (math.radians(90 - 20 * t), 0, math.radians(18 * (1 - t))), 0.72 - 0.25 * t)

# ---------- camera ----------
SHOTS = {"icon": ((-16, -40, 30), (0, 1.5, 3.0), 62),
         "wide": ((-26, -58, 15), (0, 1.0, 4.5), 70),
         "hero": ((0, -80, 17), (-11, 9, 12.5), 42)}
CAM_LOC, CAM_TGT, CAM_LENS = SHOTS[shot]
cam = bpy.data.cameras.new("cam"); cam.lens = CAM_LENS
co = bpy.data.objects.new("cam", cam); sc.collection.objects.link(co); sc.camera = co
target = Vector(CAM_TGT)
co.location = Vector(CAM_LOC)
co.rotation_euler = (target - co.location).to_track_quat("-Z", "Y").to_euler()
cam.dof.use_dof = True
cam.dof.focus_distance = (target - co.location).length
cam.dof.aperture_fstop = 4.0

bpy.ops.render.render()
bpy.data.images["Render Result"].save_render(out)
print("saved", out)
