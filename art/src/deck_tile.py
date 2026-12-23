"""Render the stream deck's 3D material maps (run once, offline; the PNGs ship with the app).
  tile: a neutral glass 'pillow' tile seen straight on — the deck tints it with the user's colours
  bubbles: out-of-focus glass bubbles on black — screened over the deck background
Usage: python3 maps.py tile OUT.png SIZE SPP | python3 maps.py bubbles OUT.png W H SPP"""
import sys, math
import bpy, addon_utils
from mathutils import Vector

kind, out = sys.argv[1], sys.argv[2]
bpy.ops.wm.read_factory_settings(use_empty=True)
try:
    addon_utils.enable("cycles", default_set=True)
except Exception:
    pass
sc = bpy.context.scene
sc.render.engine = "CYCLES"; sc.cycles.device = "CPU"; sc.cycles.use_denoising = True
sc.view_settings.view_transform = "Standard"; sc.view_settings.look = "None"
world = bpy.data.worlds.new("w"); sc.world = world; world.use_nodes = True
wn = world.node_tree; bg = wn.nodes["Background"]


def principled(name, **kw):
    m = bpy.data.materials.new(name); m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    for k, v in kw.items():
        b.inputs[k].default_value = v
    return m


def world_gradient(axis, stops, strength):
    tc = wn.nodes.new("ShaderNodeTexCoord"); sep = wn.nodes.new("ShaderNodeSeparateXYZ")
    mr = wn.nodes.new("ShaderNodeMapRange"); ramp = wn.nodes.new("ShaderNodeValToRGB")
    mr.inputs["From Min"].default_value, mr.inputs["From Max"].default_value = -1.0, 1.0
    wn.links.new(tc.outputs["Generated"], sep.inputs[0]); wn.links.new(sep.outputs[axis], mr.inputs["Value"])
    wn.links.new(mr.outputs["Result"], ramp.inputs["Fac"])
    cr = ramp.color_ramp
    cr.elements[0].position, cr.elements[0].color = stops[0]
    cr.elements[1].position, cr.elements[1].color = stops[-1]
    for p, c in stops[1:-1]:
        e = cr.elements.new(p); e.color = c
    wn.links.new(ramp.outputs["Color"], bg.inputs["Color"]); bg.inputs["Strength"].default_value = strength


if kind == "tile":
    S, spp = int(sys.argv[3]), int(sys.argv[4])
    sc.cycles.samples = spp
    sc.render.resolution_x = sc.render.resolution_y = S
    sc.render.film_transparent = True
    # pillow tile: beveled slab + subdivision so the face domes a little
    bpy.ops.mesh.primitive_cube_add(size=2)
    t = bpy.context.object; t.scale = (1, 1, 0.16); bpy.ops.object.transform_apply(scale=True)
    bv = t.modifiers.new("b", "BEVEL"); bv.width, bv.segments, bv.limit_method = 0.42, 14, "NONE"
    bv.profile = 0.62
    bpy.ops.object.modifier_apply(modifier="b")
    ss = t.modifiers.new("s", "SUBSURF"); ss.levels = ss.render_levels = 3
    bpy.ops.object.modifier_apply(modifier="s")
    # dome the face: z grows toward the centre so the coat picks up a sheen gradient
    for v in t.data.vertices:
        if v.co.z > 0.05:
            d2 = v.co.x ** 2 + v.co.y ** 2
            v.co.z += 0.45 * max(0.0, 1 - d2 / 2.0)
    bpy.ops.object.shade_smooth()
    t.data.materials.append(principled("jelly", **{"Base Color": (0.55, 0.55, 0.55, 1), "Roughness": 0.25,
                                                   "Subsurface Weight": 0.5, "Subsurface Radius": (0.6, 0.6, 0.6),
                                                   "Coat Weight": 1.0, "Coat Roughness": 0.02, "Coat IOR": 1.5}))
    # sky above/behind the viewer: bright toward +Y (top of the tile), dark below
    world_gradient("Y", [(0.0, (0.02, 0.02, 0.02, 1)), (0.5, (0.25, 0.25, 0.25, 1)), (0.75, (0.9, 0.9, 0.9, 1)),
                         (1.0, (1.0, 1.0, 1.0, 1))], 0.30)
    # key softbox up-left-front: the single light every tile shares
    k = bpy.data.lights.new("key", "AREA"); k.shape = "RECTANGLE"; k.size, k.size_y = 4.0, 1.2; k.energy = 70
    ko = bpy.data.objects.new("key", k); sc.collection.objects.link(ko)
    ko.location = (-1.2, 2.6, 3.2); ko.rotation_euler = (math.radians(-38), math.radians(-12), 0)
    sh = bpy.data.lights.new("sheen", "AREA"); sh.shape = "RECTANGLE"; sh.size, sh.size_y = 9.0, 4.0; sh.energy = 90
    sho = bpy.data.objects.new("sheen", sh); sc.collection.objects.link(sho)
    sho.location = (0, 3.2, 5.0); sho.rotation_euler = (math.radians(-30), 0, 0)
    f = bpy.data.lights.new("fill", "AREA"); f.size = 6; f.energy = 8
    fo = bpy.data.objects.new("fill", f); sc.collection.objects.link(fo); fo.location = (0, -3, 4)
    fo.rotation_euler = (math.radians(35), 0, 0)
    cam = bpy.data.cameras.new("c"); cam.type = "ORTHO"; cam.ortho_scale = 2.06
    co = bpy.data.objects.new("c", cam); sc.collection.objects.link(co); sc.camera = co
    co.location = (0, 0, 10)
else:
    W, Hh, spp = int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
    sc.cycles.samples = spp
    sc.render.resolution_x, sc.render.resolution_y = W, Hh
    world_gradient("Z", [(0.0, (0, 0, 0, 1)), (1.0, (0.025, 0.025, 0.025, 1))], 1.0)
    bub = principled("bubble", **{"Base Color": (1, 1, 1, 1), "Transmission Weight": 1.0, "Roughness": 0.0,
                                  "IOR": 1.1, "Coat Weight": 1.0})
    for (x, y, z, r) in [(-6.5, 8, 3.2, 1.3), (5.8, 4, -2.6, 0.8), (7.2, 14, 3.4, 1.9), (-3, 2, -3.0, 0.55),
                         (1.5, 10, 4.2, 0.9), (-8.5, 16, -1.5, 2.1), (3.2, 6, 0.6, 0.45), (9.5, 9, -1.0, 0.7)]:
        bpy.ops.mesh.primitive_uv_sphere_add(radius=r, location=(x, y, z), segments=64, ring_count=32)
        o = bpy.context.object; bpy.ops.object.shade_smooth(); o.data.materials.append(bub)
    k = bpy.data.lights.new("key", "AREA"); k.size = 8; k.energy = 3000
    ko = bpy.data.objects.new("key", k); sc.collection.objects.link(ko)
    ko.location = (-10, -6, 12); ko.rotation_euler = (math.radians(45), 0, math.radians(-45))
    r_ = bpy.data.lights.new("rim", "AREA"); r_.size = 10; r_.energy = 900
    ro = bpy.data.objects.new("rim", r_); sc.collection.objects.link(ro)
    ro.location = (10, 20, 6); ro.rotation_euler = (math.radians(-70), 0, math.radians(150))
    cam = bpy.data.cameras.new("c"); cam.lens = 35
    co = bpy.data.objects.new("c", cam); sc.collection.objects.link(co); sc.camera = co
    co.location = (0, -10, 0); co.rotation_euler = (math.radians(90), 0, 0)
    cam.dof.use_dof = True; cam.dof.focus_distance = 16; cam.dof.aperture_fstop = 1.4

bpy.ops.render.render()
bpy.data.images["Render Result"].save_render(out)
print("saved", out)
