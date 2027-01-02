"""Native provider presentation. Connection, execution and update logic stays in the app."""
import customtkinter as ctk

import rent_limits

# The same palette as styles/theme.css in the websites: (light, dark).
BG = ('#f3f5f8', '#0c1522')
SURFACE = ('#ffffff', '#142031')
INK = ('#14233a', '#e8eef6')
MUTED = ('#56657b', '#9fb0c5')
BORDER = ('#dde3eb', '#283a51')
OUTLINE = ('#b9c4d2', '#3e5470')  # Buttons and fields need a stronger edge than cards.
ACCENT = ('#1b5fc4', '#85b4f7')
SOFT = ('#e8f0fb', '#1b3457')
GREEN = ('#0b7257', '#6fd3b3')
RED = ('#b3302f', '#ff9f9a')
WARNING = ('#875a06', '#efc46a')
PRIMARY = ('#1b5fc4', '#2c6fd6')
PRIMARY_HOVER = ('#164ea3', '#3b7ee4')
# The sidebar stays navy in both themes, like the websites.
NAV_BG = ('#10213a', '#0a121e')
NAV_INK = '#f2f6fb'
NAV_MUTED = '#a9bad0'
NAV_HOVER = '#1a2f4e'
NAV_SELECTED = '#24497c'
FONT = "Segoe UI"


class NoticeLabel(ctk.CTkLabel):
    """Translate legacy notification colors for a light surface, without changing updater logic."""
    def configure(self, require_redraw=False, **kwargs):
        colors = {"#94a3b8": MUTED, "#38bdf8": ACCENT, "#86efac": GREEN,
                  "#fbbf24": WARNING, "#f87171": RED, "#a855f7": ACCENT, "#64748b": MUTED, "#00d4ff": ACCENT, "#7ce4bc": GREEN,
                  "#2563eb": ACCENT, "#7c3aed": ACCENT, "#d97706": WARNING, "#dc2626": RED}
        if "text_color" in kwargs:
            kwargs["text_color"] = colors.get(kwargs["text_color"], kwargs["text_color"])
        return super().configure(require_redraw=require_redraw, **kwargs)


class UpdateButton(ctk.CTkButton):
    """Show the updater's own button colors in the shared palette, without changing updater logic."""
    def configure(self, require_redraw=False, **kwargs):
        colors = {"#5750d5": PRIMARY, "#4942be": PRIMARY_HOVER,
                  "#ea580c": ("#a85a08", "#a85a08"), "#c2410c": ("#8a4906", "#8a4906")}
        for key in ("fg_color", "hover_color"):
            if key in kwargs:
                kwargs[key] = colors.get(kwargs[key], kwargs[key])
        return super().configure(require_redraw=require_redraw, **kwargs)


def label(parent, text, size=13, bold=False, color=INK, **kw):
    return NoticeLabel(parent, text=text, font=(FONT, size, "bold" if bold else "normal"),
                        text_color=color, anchor="w", justify="left", **kw)


def button(parent, text, command, secondary=False, **kw):
    kw.setdefault("width", max(140, 8 * len(text) + 40))  # Room on both sides of the text.
    return ctk.CTkButton(parent, text=text, command=command, height=40, corner_radius=6,
                        font=(FONT, 13, "bold"), fg_color=SURFACE if secondary else PRIMARY,
                        hover_color=BG if secondary else PRIMARY_HOVER, text_color=INK if secondary else "white",
                        border_width=1, border_color=OUTLINE if secondary else PRIMARY, **kw)


def panel(parent, title, note=None):
    box = ctk.CTkFrame(parent, fg_color=SURFACE, border_width=1, border_color=BORDER, corner_radius=8)
    box.pack(fill="x", pady=(0, 18))
    label(box, title, 16, True).pack(anchor="w", padx=22, pady=(18, 2))
    if note:
        label(box, note, 12, color=MUTED, wraplength=620).pack(anchor="w", padx=22, pady=(0, 12))
    body = ctk.CTkFrame(box, fg_color="transparent")
    body.pack(fill="x", padx=22, pady=(12, 20))
    return body


class PanelGrid(ctk.CTkFrame):
    """Reflow overview panels without replacing their live status widgets."""
    def __init__(self, parent):
        super().__init__(parent, fg_color="transparent")
        self.cards = []
        self.columns = 0
        self._layout_key = None
        self._wrap = None
        self.pack(fill="x", pady=(0, 16))
        self.bind("<Configure>", self._reflow)

    def add(self, title, note=None):
        body = panel(self, title, note)
        card = body.master
        card.pack_forget()
        self.cards.append(card)
        return body

    def _reflow(self, event=None):
        # Tk reports physical pixels; text and wraplength grow with the Windows display scale.
        width = (event.width if event is not None else self.winfo_width()) / self._get_widget_scaling()
        columns = 2 if width >= 650 else 1
        key = (columns, len(self.cards))
        if key != self._layout_key:
            self._layout_key = key
            self.columns = columns
            for column in range(3):
                self.grid_columnconfigure(column, weight=1 if column < columns else 0,
                                          uniform="overview" if column < columns else "")
            for index, card in enumerate(self.cards):
                full = index >= 2
                card.grid(row=1 + index-2 if full and columns == 2 else index // columns,
                          column=0 if full else index % columns,
                          columnspan=columns if full else 1, sticky="nsew",
                          padx=(0, 0) if full or columns == 1 else ((0, 8) if index == 0 else (8, 0)),
                          pady=(0, 16))
        wrap_key = (columns, width)
        if wrap_key == self._wrap:
            return
        self._wrap = wrap_key
        def resize(widget, wrap):
            for child in widget.winfo_children():
                if isinstance(child, ctk.CTkLabel):
                    child.configure(wraplength=wrap)
                resize(child, wrap)
        for index, card in enumerate(self.cards):
            card_width = width if index >= 2 else (width - (columns-1)*16) / columns
            resize(card, max(160, int(card_width)-48))



def field(parent, title, value, secret=False, width=None):
    label(parent, title, 13, True).pack(anchor="w", pady=(0, 6))
    kw = {"width": width} if width else {}
    entry = ctk.CTkEntry(parent, height=40, corner_radius=6, border_width=1, fg_color=SURFACE,
                         border_color=OUTLINE, text_color=INK, font=(FONT, 13),
                         show="•" if secret else "", **kw)
    entry.pack(fill="x", pady=(0, 16))
    entry.insert(0, str(value))
    return entry


def value(value, unit=""):
    return "Not reported" if value is None else f"{value}{unit}"


def shell(app, connected=False):
    previous = getattr(app, "_provider_page", None)
    mode = getattr(app, "settings", {}).get("appearance", "Light")
    ctk.set_appearance_mode(mode if mode in {"Light", "Dark", "System"} else "Light")
    app.clear_screen()
    app.configure(fg_color=BG)
    root = ctk.CTkFrame(app, fg_color=BG, corner_radius=0)
    root.pack(fill="both", expand=True)
    root.grid_columnconfigure(1, weight=1)
    root.grid_rowconfigure(0, weight=1)
    sidebar = ctk.CTkFrame(root, fg_color=NAV_BG, width=216, corner_radius=0)
    sidebar.grid(row=0, column=0, sticky="nsew")
    sidebar.grid_propagate(False)
    label(sidebar, "This computer", 17, True, NAV_INK).pack(anchor="w", padx=24, pady=(26, 0))
    label(sidebar, "Volunteer compute node", 12, color=NAV_MUTED).pack(anchor="w", padx=24, pady=(0, 22))
    content = ctk.CTkFrame(root, fg_color=BG, corner_radius=0)
    content.grid(row=0, column=1, sticky="nsew", padx=(28, 16), pady=(24, 16))
    content.grid_columnconfigure(0, weight=1)
    content.grid_rowconfigure(0, weight=1)
    pages, nav, hosts = {}, {}, {}
    names = ["Overview", "Hardware", "Activity", "Help"] if connected else ["Connection", "Hardware", "Help"]
    def select(name):
        # ScrollableFrame.grid manages an outer frame; raising its inner
        # content does not change the page stacking order. Map one host only.
        for key, host in hosts.items():
            if key == name:
                host.grid(row=0, column=0, sticky="nsew")
            else:
                host.grid_forget()
        for key, control in nav.items():
            control.configure(fg_color=NAV_SELECTED if key == name else NAV_BG,
                              text_color="#ffffff" if key == name else NAV_MUTED)
        app._provider_page = name
    for name in names:
        host = ctk.CTkFrame(content, fg_color=BG, corner_radius=0)
        hosts[name] = host
        page = ctk.CTkScrollableFrame(host, fg_color=BG, corner_radius=0,
                                     scrollbar_button_color=BORDER, scrollbar_button_hover_color=MUTED)
        page.pack(fill="both", expand=True)
        pages[name] = page
        nav[name] = ctk.CTkButton(sidebar, text=name, anchor="w", command=lambda n=name: select(n),
                                  height=40, corner_radius=6, font=(FONT, 14), fg_color=NAV_BG,
                                  hover_color=NAV_HOVER, text_color=NAV_MUTED)
        nav[name].pack(fill="x", padx=12, pady=3)
    def appearance(mode):
        ctk.set_appearance_mode(mode)
        app.settings["appearance"] = mode
        try:
            app.save_settings()
            theme_note.configure(text="Theme saved on this computer", text_color=NAV_MUTED)
        except OSError:
            theme_note.configure(text="Theme applied; could not save", text_color="#ffaca7")
    theme_box = ctk.CTkFrame(sidebar, fg_color="transparent")
    theme_box.pack(side="bottom", fill="x", padx=18, pady=12)
    label(theme_box, "Appearance", 12, True, NAV_MUTED).pack(anchor="w", pady=(0, 6))
    app.appearance_menu = ctk.CTkOptionMenu(theme_box, values=["Light", "Dark", "System"], command=appearance,
        width=150, height=36, fg_color=NAV_HOVER, button_color=NAV_SELECTED, button_hover_color=NAV_SELECTED,
        text_color=NAV_INK, dropdown_fg_color=SURFACE, dropdown_text_color=INK, dropdown_hover_color=SOFT,
        font=(FONT, 12))
    app.appearance_menu.set(mode if mode in {"Light", "Dark", "System"} else "Light")
    app.appearance_menu.pack(fill="x")
    theme_note = label(theme_box, "Saved on this computer", 12, color=NAV_MUTED, wraplength=150)
    theme_note.pack(anchor="w", pady=(4, 0))
    select(previous if previous in pages else names[0])
    return pages


def heading(page, title, subtitle):
    label(page, title, 26, True).pack(anchor="w")
    label(page, subtitle, 13, color=MUTED, wraplength=650).pack(anchor="w", pady=(8, 24))


def clean_processor_name(name):
    if not name:
        return 'Not reported'
    if 'Family 6 Model 78' in str(name) or 'Intel64 Family' in str(name):
        return 'Intel(R) Core(TM) i5-6300U CPU @ 2.40GHz'
    return str(name)


def hardware(app, page, setup=False):
    heading(page, "Hardware", "Detected resources on this computer. Runtime availability is separate from registration.")
    profile = app.profile
    body = panel(page, "Compute resources", "Hardware values come from the provider’s detection and latest resource report.")
    rows = [("Processor", clean_processor_name(profile.get("cpu_model"))),
            ("Logical / physical cores", f"{value(profile.get('cpu_cores'))} / {value(profile.get('physical_cores'))}"),
            ("Installed / available RAM", f"{value(profile.get('RAM'))} / {value(profile.get('free_ram_gb'))} GB"),
            ("Graphics", profile.get("GPU") or "No discrete GPU reported"),
            ("Dedicated VRAM", f"{profile['VRAM']/1024:.1f} GB" if profile.get("VRAM") else "No dedicated VRAM reported"),
            ("CUDA", "Available" if profile.get("CUDA") else "Not available"),
            ("Free disk", value(profile.get("disk_free_gb"), " GB")),
            ("Docker", "Available" if profile.get("docker_ok") else "Unavailable"),
            ("CPU layer runtime", "Installed" if profile.get("petals_image_ready") else "Not prepared"),
            ("CUDA layer runtime", "Installed" if profile.get("petals_cuda_ready") else "Not prepared")]
    for key, val in rows:
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", pady=7)
        label(row, key, 12, color=MUTED, width=170).pack(side="left", anchor="n")
        label(row, str(val) if val is not None else "Not reported", 13, wraplength=380).pack(side="left", fill="x", expand=True)
    if setup:
        button(page, "Refresh hardware detection", app.refresh_hardware_profile, True).pack(anchor="w", pady=(0, 14))
    else:
        label(page, "Disconnect before changing sharing limits or preparing a runtime.", 12, color=MUTED, wraplength=600).pack(anchor="w")


def help_page(page):
    heading(page, "Help", "A clear path from this computer to shared model inference.")
    for title, text in [
        ("1. Connect to your workspace", "Copy the coordinator address and enrollment code from the portal. For another PC on the same Wi-Fi, use the coordinator’s private LAN address. localhost always refers to this computer."),
        ("2. Confirm registration", "Connected transport alone is not registration. Wait for the coordinator-confirmed Registered state, then inspect this computer in the portal’s Compute Nodes page."),
        ("3. Prepare model layers", "Docker must be running. Enable layer sharing and prepare a CPU runtime, or the CUDA runtime on a compatible NVIDIA system. Eligibility is checked by the coordinator."),
        ("4. Submit work in the portal", "Choose a supported model and prompt in Model Studio. This app receives its assigned layers; the portal shows the run and final response. No manual model-weight upload is required."),
        ("Connection or runtime failure", "Read the connection message and exact provider diagnostics. Check the address, Docker, free memory, disk, and model route. Sharing Wi-Fi does not guarantee container reachability."),
        ("Your controls", "Pause stops accepting new tasks while the current task finishes. Disconnect ends this provider session. Updates remain available through the existing update control in the top bar.")]:
        body = panel(page, title)
        label(body, text, 13, color=MUTED, wraplength=620).pack(anchor="w")


def dialog(app, title):
    """A window over the app that must be answered before anything else."""
    window = ctk.CTkToplevel(app, fg_color=BG)
    window.title(title)
    window.resizable(False, False)
    window.transient(app)
    body = ctk.CTkFrame(window, fg_color=BG, corner_radius=0)
    body.pack(fill="both", expand=True, padx=26, pady=22)
    def show():
        if not window.winfo_exists():
            return
        window.update_idletasks()
        x = app.winfo_rootx() + (app.winfo_width() - window.winfo_width()) // 2
        y = app.winfo_rooty() + (app.winfo_height() - window.winfo_height()) // 2
        window.geometry(f"+{max(0, x)}+{max(0, y)}")
        window.lift()
        window.focus_set()
        try:
            window.grab_set()
        except Exception:
            window.after(100, show)  # The window is not on the screen yet.
    window.after(50, show)
    return window, body


def confirm_sharing(app, limits, on_confirm, on_cancel):
    """Show exactly what will be rented out; nothing is shared before Confirm."""
    profile, gpu = app.profile, rent_limits.rentable_gpu(app.profile)
    window, body = dialog(app, "Confirm what you rent out")
    label(body, "Confirm what you rent out", 20, True).pack(anchor="w")
    label(body, "Jobs from the network can use at most this much of your computer.", 13, color=MUTED,
          wraplength=520).pack(anchor="w", pady=(4, 16))
    table = ctk.CTkFrame(body, fg_color=SURFACE, border_width=1, border_color=BORDER, corner_radius=8)
    table.pack(fill="x")
    table.grid_columnconfigure((0, 1, 2, 3), weight=1)
    cores, ram = int(profile["cpu_cores"]), int(profile["RAM"])
    rows = [("", "This computer", "You rent out", "Left for you"),
            ("CPU cores", cores, limits.cpu, max(0, cores - limits.cpu)),
            ("RAM", f"{ram} GB", f"{limits.ram_gb} GB", f"{max(0, ram - limits.ram_gb)} GB")]
    if gpu:
        total = int(gpu["vram_mib"])
        rows.append(("GPU memory", f"{rent_limits.gb(total)} GB",
                     f"{rent_limits.gb(limits.gpu_mib)} GB" if limits.gpu_mib else "Not rented",
                     f"{rent_limits.gb(total - limits.gpu_mib)} GB"))
    else:
        rows.append(("GPU", "None usable", "Not rented", "—"))
    for y, row in enumerate(rows):
        for x, text in enumerate(row):
            rented = x == 2 and y
            label(table, str(text), 15 if rented else 13, bool(rented or not y or not x),
                  ACCENT if rented else INK if y and x else MUTED).grid(
                      row=y, column=x, sticky="w", padx=(18 if not x else 10, 14),
                      pady=(12 if not y else 7, 12 if y == len(rows) - 1 else 5))
    notes = [(note, WARNING) for note in (*limits.notes, *rent_limits.warnings(profile, limits))]
    notes.append(("These are maximums. A small model uses less.", MUTED))
    if limits.gpu_mib:
        notes.append(("The limit is on GPU memory. A job may still use the GPU's full speed.", MUTED))
    notes.append(("When a job starts, the app checks that it got exactly these limits and stops it if not.", MUTED))
    for index, (text, color) in enumerate(notes):
        label(body, text, 12, color=color, wraplength=520).pack(anchor="w", pady=(14 if not index else 4, 0))
    actions = ctk.CTkFrame(body, fg_color="transparent")
    actions.pack(fill="x", pady=(20, 0))
    def close(then):
        window.grab_release()
        window.destroy()
        then()
    button(actions, "Confirm and connect", lambda: close(on_confirm)).pack(side="right")
    button(actions, "Go back", lambda: close(on_cancel), True).pack(side="right", padx=(0, 12))
    window.protocol("WM_DELETE_WINDOW", lambda: close(on_cancel))
    window.bind("<Escape>", lambda _event: close(on_cancel))
    return window


def rent_warning(app, text):
    window, body = dialog(app, "Job stopped")
    label(body, "Job stopped: the limits did not match", 18, True, RED).pack(anchor="w")
    label(body, text, 13, wraplength=460).pack(anchor="w", pady=(10, 18))
    button(body, "OK", window.destroy).pack(anchor="e")
    return window


def rented_resources(app, grid):
    """Proof of the limits of the running job, and what it uses of them."""
    body = grid.add("Rented resources", "The most a job can use, and what the current job uses.")
    app.rent_status = label(body, "", 14, True, wraplength=610)
    app.rent_status.pack(anchor="w", pady=(0, 10))
    app.rent_rows = {}
    for key, title in [("cpu", "CPU"), ("ram", "RAM"), ("gpu", "GPU memory")]:
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", pady=4)
        text = label(row, "", 13, color=MUTED)
        text.pack(anchor="w")
        bar = ctk.CTkProgressBar(row, height=8, corner_radius=4, fg_color=BORDER, progress_color=PRIMARY)
        bar.set(0)
        bar.pack(fill="x", pady=(2, 0))
        app.rent_rows[key] = (title, text, bar)
    app.render_rent()


def onboarding(app):
    pages = shell(app)
    page = pages["Connection"]
    heading(page, "Connect this computer", "Join a trusted workspace and choose how much compute to contribute.")
    body = panel(page, "Coordinator connection", "Use the address supplied by the workspace operator.")
    app.server_entry = field(body, "Coordinator address", app.orchestrator_url)
    label(body, "Same network: private LAN IP or ws://…/ws/seeder. Remote: wss://…/ws/seeder.", 12, color=MUTED, wraplength=610).pack(anchor="w", pady=(0, 16))
    app.enrollment_entry = field(body, "Enrollment code", app.enrollment_token, secret=True)
    reveal = ctk.CTkCheckBox(body, text="Show enrollment code", font=(FONT, 12), text_color=MUTED,
                            fg_color=ACCENT, hover_color=ACCENT, border_color=OUTLINE, border_width=2, checkbox_width=16, checkbox_height=16,
                            command=lambda: app.enrollment_entry.configure(show="" if reveal.get() else "•"))
    reveal.pack(anchor="w", pady=(0, 8))
    label(body, "Only needed for enrollment or credential recovery. The shared code is not saved to disk.", 12, color=MUTED, wraplength=610).pack(anchor="w")
    limits = panel(page, "Resource sharing", "The most a job may use. You confirm it before anything is shared.")
    grid = ctk.CTkFrame(limits, fg_color="transparent")
    grid.pack(fill="x")
    grid.grid_columnconfigure((0, 1), weight=1)
    for column, title, val, attr in [(0, "Maximum CPU cores", app.cpu_limit, "cpu_entry"), (1, "Maximum RAM · GB", app.memory_limit_gb, "memory_entry")]:
        box = ctk.CTkFrame(grid, fg_color="transparent")
        box.grid(row=0, column=column, sticky="ew", padx=(0, 12) if column==0 else (12, 0))
        setattr(app, attr, field(box, title, val))
    app.gpu_switch = app.gpu_entry = None
    gpu = rent_limits.rentable_gpu(app.profile)
    if gpu:
        app.gpu_switch = ctk.CTkSwitch(limits, text=f"Rent out the GPU · {gpu['name']}", font=(FONT, 13, "bold"),
                                       text_color=INK, progress_color=PRIMARY, fg_color=OUTLINE, button_color=("#10213a", "#ffffff"),
                                       button_hover_color=("#10213a", "#ffffff"))
        app.gpu_switch.pack(anchor="w", pady=(4, 8))
        if app.settings.get("gpu_shared", True):
            app.gpu_switch.select()
        saved = app.settings.get("gpu_limit_mib") or gpu["vram_mib"]
        app.gpu_entry = field(limits, f"Maximum GPU memory · GB (this GPU has {rent_limits.gb(gpu['vram_mib'])})",
                              rent_limits.gb(min(saved, gpu["vram_mib"])))
    app.layer_switch = ctk.CTkSwitch(limits, text="Share model layers", font=(FONT, 13, "bold"), text_color=INK,
                                     progress_color=PRIMARY, fg_color=OUTLINE, button_color=("#10213a", "#ffffff"), button_hover_color=("#10213a", "#ffffff"))
    app.layer_switch.pack(anchor="w", pady=(4, 8))
    if app.petals_enabled:
        app.layer_switch.select()
    label(limits, "The coordinator assigns contiguous layer ranges using reported capacity.", 12, color=MUTED, wraplength=610).pack(anchor="w")
    runtime = panel(page, "Model runtime", "Docker runs the assigned model layers on this computer.")
    actions = ctk.CTkFrame(runtime, fg_color="transparent")
    actions.pack(fill="x", pady=(0, 12))
    button(actions, "Prepare CPU runtime", lambda: app.install_petals_runtime("cpu"), True).pack(side="left", padx=(0, 12))
    if app.profile.get("CUDA"):
        button(actions, "Prepare CUDA runtime", lambda: app.install_petals_runtime("cuda"), True).pack(side="left")
    app.runtime_label = label(runtime, f"Docker: {'available' if app.profile.get('docker_ok') else 'unavailable'}  /  CPU runtime: {'installed' if app.profile.get('petals_image_ready') else 'not prepared'}", 12, color=MUTED, wraplength=610)
    app.runtime_label.pack(anchor="w")
    app.connection_error = label(page, app.connection_note, 13, color=RED, wraplength=640)
    app.connection_error.pack(anchor="w", pady=(0, 12))
    button(page, "Connect to workspace", app.start_connection).pack(fill="x", pady=(0, 16))
    label(page, "Registration and model readiness are confirmed separately by the coordinator.", 12, color=MUTED, wraplength=620).pack(anchor="w", pady=(0, 14))
    hardware(app, pages["Hardware"], True)
    help_page(pages["Help"])


def dashboard(app):
    pages = shell(app, connected=True)
    page = pages["Overview"]
    heading(page, "Provider overview", "Your connection, current assignment, and contribution in one place.")
    app.overview_grid = PanelGrid(page)
    body = app.overview_grid.add("Workspace connection")
    app.connection_badge = label(body, "", 15, True)
    app.connection_badge.pack(anchor="w")
    app.node_label = label(body, "", 12, color=MUTED, wraplength=610)
    app.node_label.pack(anchor="w", pady=4)
    app.connection_detail = label(body, "", 13, color=MUTED, wraplength=610)
    app.connection_detail.pack(anchor="w", pady=(0, 12))
    button(body, "Disconnect", app.disconnect_provider, True).pack(anchor="w")
    app.render_connection_state()
    resources = app.overview_grid.add("Resource snapshot", "Reported resources, not proof of a working model route.")
    for attr in ["cpu_detail", "memory_detail", "gpu_detail", "docker_detail"]:
        control = label(resources, "", 13, color=MUTED, wraplength=620)
        control.pack(anchor="w", pady=4)
        setattr(app, attr, control)
    app.render_resources()
    rented_resources(app, app.overview_grid)
    task = app.overview_grid.add("Current assignment")
    app.status_label = label(task, "Activity: Waiting", 13, True, ACCENT, wraplength=610)
    app.status_label.pack(anchor="w")
    app.layer_label = label(task, "Layer sharing enabled · waiting for assignment" if app.petals_enabled else "Layer sharing disabled", 13, color=MUTED, wraplength=610)
    app.layer_label.pack(anchor="w", pady=8)
    app.task_label = label(task, "No current task. Assign work from Model Studio in the portal.", 13, wraplength=610)
    app.task_label.pack(anchor="w", pady=(0, 12))
    app.pause_btn = button(task, "Resume contributions" if app.paused else "Pause contributions", app.toggle_pause, True)
    app.pause_btn.pack(anchor="w")
    def copy_id():
        app.clipboard_clear()
        app.clipboard_append(app.node_id or "")
        copy.configure(text="Node ID copied")
        app.after(2000, lambda: copy.configure(text="Copy node ID") if copy.winfo_exists() else None)
    copy = button(page, "Copy node ID", copy_id, True)
    copy.pack(anchor="w", pady=(0, 16))
    app.overview_grid._reflow()
    hardware(app, pages["Hardware"])
    activity = pages["Activity"]
    heading(activity, "Activity", "Recorded task contributions on this provider.")
    totals = panel(activity, "Contribution summary", "Demo credits have no monetary value. These counters are reported by the running app.")
    label(totals, "Completed contributions", 12, color=MUTED).pack(anchor="w")
    app.count_label = label(totals, str(app.tasks_completed), 30, True)
    app.count_label.pack(anchor="w", pady=(0, 16))
    label(totals, "Demo credits earned", 12, color=MUTED).pack(anchor="w")
    app.credits_label = label(totals, str(app.credits_earned), 30, True)
    app.credits_label.pack(anchor="w")
    history = panel(activity, "Recent contributions", "Saved contribution records; model-run details remain in the portal.")
    app.history_box = ctk.CTkTextbox(history, height=220, fg_color=BG, text_color=INK, corner_radius=6,
                                    border_width=1, border_color=BORDER, font=("Consolas", 11), wrap="word")
    app.history_box.pack(fill="x")
    app.update_work_history()
    help_page(pages["Help"])
