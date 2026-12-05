extends SceneTree
# Cart-pole for a atelier experiment, run by sim.sh:
#   godot --headless --script sim.gd -- CONFIG.json OUT.json
# The dynamics are the classic cart-pole (Barto, Sutton and Anderson 1983; Gym's CartPole) with a
# linear state-feedback controller, integrated at 240 Hz. The whole run is computed before the
# first frame and the video plays that trajectory back, so the metrics and the video agree.

const FPS := 60
const SUB := 4
const FAIL_ANGLE := 0.2094395  # 12 degrees, Gym's threshold
const TRACK := 2.4
const AFTER_FAIL_FRAMES := 60  # keep rendering a second of the fall

var cfg := {}
var frames: Array = []  # per frame: [x, theta, force, pushing]
var result := {}
var frame := 0
var cart: Node3D
var pivot: Node3D
var force_bar: Node3D
var push_bar: Node3D
var hud: Label


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() != 2:
		_fail("usage: godot --script sim.gd -- CONFIG.json OUT.json")
		return
	var parsed = JSON.parse_string(FileAccess.get_file_as_string(args[0]))
	if typeof(parsed) != TYPE_DICTIONARY:
		_fail("%s is missing or not a JSON object" % args[0])
		return
	cfg = parsed
	result = _simulate()
	var out := FileAccess.open(args[1], FileAccess.WRITE)
	if out == null:
		_fail("cannot write %s" % args[1])
		return
	out.store_string(JSON.stringify(result, " ", false) + "\n")
	out.close()
	if DisplayServer.get_name() == "headless":
		quit(0)
		return
	_build_scene()
	_show(0)
	process_frame.connect(_on_frame)


func _fail(message: String) -> void:
	printerr("sim.gd: " + message)
	quit(2)


func _num(d: Dictionary, key: String, default: float) -> float:
	return float(d.get(key, default))


func _simulate() -> Dictionary:
	var g := 9.8
	var m_cart := _num(cfg, "cart_mass", 1.0)
	var m_pole := _num(cfg, "pole_mass", 0.1)
	var l := _num(cfg, "pole_half_length", 0.5)
	var f_max := _num(cfg, "force_max", 10.0)
	var seconds := _num(cfg, "seconds", 10.0)
	var gains: Dictionary = cfg.get("gains", {})
	var k := [_num(gains, "x", 0), _num(gains, "x_dot", 0), _num(gains, "theta", 0), _num(gains, "theta_dot", 0)]
	var push: Dictionary = cfg.get("push", {})
	var push_at := _num(push, "at", -1.0)
	var push_end := push_at + _num(push, "duration", 0.0)
	var push_f := _num(push, "force", 0.0)

	var total := m_cart + m_pole
	var pml := m_pole * l
	var x := 0.0
	var xd := 0.0
	var th := _num(cfg, "theta0", 0.15)
	var td := 0.0
	var h := 1.0 / (FPS * SUB)
	var n := int(round(seconds * FPS))
	var fail_frame := -1
	var sum_th := 0.0
	var sum_u := 0.0
	var max_x := 0.0
	for i in n:
		if fail_frame >= 0 and i >= fail_frame + AFTER_FAIL_FRAMES:
			break
		var u := 0.0
		var pushing := false
		for s in SUB:
			var t := (i * SUB + s) * h
			u = clampf(k[0] * x + k[1] * xd + k[2] * th + k[3] * td, -f_max, f_max)
			pushing = t >= push_at and t < push_end
			var f := u + (push_f if pushing else 0.0)
			var c := cos(th)
			var sn := sin(th)
			var temp := (f + pml * td * td * sn) / total
			var tacc := (g * sn - c * temp) / (l * (4.0 / 3.0 - m_pole * c * c / total))
			var xacc := temp - pml * tacc * c / total
			x += h * xd
			xd += h * xacc
			th += h * td
			td += h * tacc
		frames.append([x, th, u, pushing])
		if fail_frame < 0:
			sum_th += absf(th)
			sum_u += absf(u)
			max_x = maxf(max_x, absf(x))
			if absf(th) > FAIL_ANGLE or absf(x) > TRACK:
				fail_frame = i
	var counted := n if fail_frame < 0 else fail_frame + 1
	return {
		"balanced": fail_frame < 0,
		"seconds_balanced": counted / float(FPS),
		"failure": "" if fail_frame < 0 else ("angle" if absf(frames[fail_frame][1]) > FAIL_ANGLE else "track"),
		"mean_abs_theta_deg": rad_to_deg(sum_th / counted),
		"max_abs_x": max_x,
		"mean_abs_force": sum_u / counted,
		"seconds": seconds,
	}


func _box(size: Vector3, color: Color, pos: Vector3, parent: Node) -> MeshInstance3D:
	var mesh := BoxMesh.new()
	mesh.size = size
	var mat := StandardMaterial3D.new()
	mat.albedo_color = color
	mat.roughness = 0.6
	mesh.material = mat
	var node := MeshInstance3D.new()
	node.mesh = mesh
	node.position = pos
	parent.add_child(node)
	return node


func _build_scene() -> void:
	var world := Node3D.new()
	root.add_child(world)

	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color("#14161b")
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color("#8a93a6")
	env.ambient_light_energy = 0.5
	var we := WorldEnvironment.new()
	we.environment = env
	world.add_child(we)

	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-55, 35, 0)
	sun.shadow_enabled = true
	world.add_child(sun)

	var cam := Camera3D.new()
	cam.position = Vector3(0, 1.1, 4.4)
	cam.basis = Basis.looking_at(Vector3(0, 0.5, 0) - cam.position)  # look_at needs the node in the tree
	cam.fov = 50
	world.add_child(cam)

	_box(Vector3(60, 0.02, 60), Color("#1d2027"), Vector3(0, -0.01, 0), world)
	_box(Vector3(2 * TRACK, 0.03, 0.06), Color("#5c6370"), Vector3(0, 0.015, 0), world)
	for side in [-1.0, 1.0]:
		_box(Vector3(0.04, 0.16, 0.3), Color("#c2413a"), Vector3(side * TRACK, 0.08, 0), world)

	cart = Node3D.new()
	world.add_child(cart)
	_box(Vector3(0.5, 0.22, 0.34), Color("#3a5bd9"), Vector3(0, 0.14, 0), cart)
	pivot = Node3D.new()
	pivot.position = Vector3(0, 0.27, 0.0)
	cart.add_child(pivot)
	var l := _num(cfg, "pole_half_length", 0.5)
	_box(Vector3(0.05, 2 * l, 0.05), Color("#e8e3d8"), Vector3(0, l, 0), pivot)
	_box(Vector3(0.11, 0.11, 0.11), Color("#e8a33d"), Vector3(0, 2 * l, 0), pivot)
	# The controller's force as a bar out of the cart's side, full length at force_max.
	force_bar = _box(Vector3(1, 0.06, 0.06), Color("#e8a33d"), Vector3(0, 0.14, 0.2), cart)
	var push_f := _num(cfg.get("push", {}), "force", 0.0)
	push_bar = _box(Vector3(0.45, 0.1, 0.1), Color("#c2413a"), Vector3(-signf(push_f) * 0.5, 0.14, 0), cart)
	push_bar.visible = false

	var layer := CanvasLayer.new()
	root.add_child(layer)
	hud = Label.new()
	hud.position = Vector2(36, 28)
	hud.add_theme_font_size_override("font_size", 26)
	hud.add_theme_color_override("font_color", Color("#e8e3d8"))
	layer.add_child(hud)


func _show(i: int) -> void:
	var st: Array = frames[i]
	cart.position.x = clampf(st[0], -TRACK - 0.6, TRACK + 0.6)
	pivot.rotation.z = -st[1]  # theta > 0 leans the pole towards +x
	var t := (i + 1) / float(FPS)
	var share := absf(st[2]) / maxf(_num(cfg, "force_max", 10.0), 0.001)
	force_bar.scale.x = maxf(share * 0.9, 0.001)
	force_bar.position.x = signf(st[2]) * (0.25 + force_bar.scale.x / 2)
	# A 0.1 s push lasts six frames, too short to see, so its marker stays up for half a second.
	var push: Dictionary = cfg.get("push", {})
	var at := _num(push, "at", -1.0)
	var shown := at >= 0 and t >= at and t < at + maxf(_num(push, "duration", 0.0), 0.5)
	push_bar.visible = shown
	var lines := [
		"%s" % cfg.get("title", "cart-pole"),
		"t %5.2f s    θ %+6.1f°    x %+5.2f m    F %+5.1f N" % [t, rad_to_deg(st[1]), st[0], st[2]],
	]
	if shown:
		lines.append("push %+.0f N for %.2f s" % [_num(push, "force", 0.0), _num(push, "duration", 0.0)])
	if i == frames.size() - 1 or (not result["balanced"] and t >= result["seconds_balanced"]):
		lines.append("balanced %.1f s" % result["seconds"] if result["balanced"] else "fell (%s) at %.2f s" % [result["failure"], result["seconds_balanced"]])
	hud.text = "\n".join(lines)


func _on_frame() -> void:
	frame += 1
	if frame >= frames.size():
		quit(0)
		return
	_show(frame)
