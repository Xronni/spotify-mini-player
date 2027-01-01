"""Frame-clock transitions for the player, without per-frame layout or CSS reloads."""
import math

from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk


def _stop(offset, alpha, tint=None):
    colour = tint.copy() if tint else Gdk.RGBA()
    colour.alpha = alpha
    stop = Gsk.ColorStop()
    stop.offset, stop.color = offset, colour
    return stop


def _render(renderer, draw, width, height, scale=1):
    """Keep a texture when supported, otherwise retain the immutable render node."""
    def capture(factor):
        frame = Gtk.Snapshot.new()
        frame.scale(factor, factor)
        draw(frame, width, height)
        return frame

    try:
        node = capture(scale).to_node()
    except (TypeError, ValueError):  # Some PyGObject builds cannot marshal GskRenderNode.
        return capture(1).to_paintable(Graphene.Size().init(width, height))
    if node is None:
        return None
    bounds = Graphene.Rect().init(0, 0, width * scale, height * scale)
    return renderer.render_texture(node, bounds)


class _Timeline:
    """Start at the first drawable frame, not at the input event."""

    def __init__(self, duration_ms):
        self.duration_us = duration_ms * 1000
        self.elapsed_us = 0
        self.last_frame = None

    def advance(self, now):
        if self.last_frame is not None:
            # Shader compilation or a missed frame must not skip the reveal.
            self.elapsed_us += min(33_333, max(0, now - self.last_frame))
        self.last_frame = now
        return min(1.0, self.elapsed_us / self.duration_us)


class GlassArtwork(Gtk.Widget):
    """Top-aligned artwork with a cheap, interruptible crossfade."""

    def __init__(self, duration_ms):
        super().__init__(valign=Gtk.Align.START, can_target=False)
        self.add_css_class("glass-art")
        self._source = self._image = self._previous = self._visible_image = None
        self._progress = 1.0
        self._duration_ms = duration_ms
        # One tiny software target avoids compiling a GPU blur or allocating
        # two window-sized offscreen targets for every artwork crossfade.
        self._renderer = Gsk.CairoRenderer()
        self.connect("unrealize", self._release_renderer)
        self._tick_id = None
        self.connect("unmap", lambda *_: self._finish())

    # A 26px blur needs much less detail than the controls. Compose at 1/5
    # scale once per cover; the frame clock only blends two small textures.
    _SIZE = (112, 90)

    def _release_renderer(self, widget):
        if self._renderer.is_realized():
            self._renderer.unrealize()

    @property
    def fading(self):
        return self._previous is not None

    def set_artwork(self, source):
        if source is self._source:
            return
        animate = self.get_mapped() and self.get_settings().props.gtk_enable_animations
        # Retarget from the last blend, even when skipping tracks rapidly.
        self._previous = self._visible_image if animate else None
        self._source, self._image = source, None
        if self._previous is not None:
            self._progress = 0.0
            self._timeline = _Timeline(self._duration_ms)
            self._prepare_ticks = 0
            if self._tick_id is None:
                self._tick_id = self.add_tick_callback(self._tick)
        else:
            self._finish()
        self.queue_draw()

    def _finish(self):
        if self._tick_id is not None:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = None
        self._progress = 1.0
        self._previous = None
        self.queue_draw()

    def _tick(self, widget, clock):
        enabled = self.get_settings().props.gtk_enable_animations
        if self._image is None and enabled and self._prepare_ticks < 12:
            self._prepare_ticks += 1
            self.queue_draw()
            return True  # Wait for the new material before starting the clock.
        t = self._timeline.advance(clock.get_frame_time())
        if t >= 1 or not enabled or self._image is None:
            self._tick_id = None
            self._finish()
            return False
        self._progress = t * t * (3 - 2 * t)
        self.queue_draw()
        return True

    def _material(self, frame, w, h):
        bounds = Graphene.Rect().init(0, 0, w, h)
        if self._source is not None:
            frame.push_opacity(0.27)
            frame.push_blur(5.2)
            self._source.snapshot(frame, w, h)
            frame.pop()
            frame.pop()
        veil = Gdk.RGBA()
        veil.parse("rgba(14,14,18,0.20)")
        frame.append_color(veil, bounds)
        # The reflections belong to this cover. Blending them here avoids
        # rebuilding the whole player's stylesheet on every animation step.
        for name, x, y, end in (("smp_card_bg2", 1, .85, .74), ("smp_card_bg", .02, .2, .65)):
            found, color = self.get_style_context().lookup_color(name)
            if found:
                origin = Graphene.Point().init(x * w, y * h)
                rx = math.sqrt(2) * max(x, 1 - x) * w
                ry = math.sqrt(2) * max(y, 1 - y) * h
                stops = [_stop(0, color.alpha, color), _stop(1, 0, color)]
                frame.append_radial_gradient(bounds, origin, rx, ry, 0, end, stops)

    def _blend(self, snapshot, w, h):
        snapshot.push_cross_fade(self._progress)
        if self._previous is not None:
            self._previous.snapshot(snapshot, w, h)
        snapshot.pop()
        if self._image is not None:
            self._image.snapshot(snapshot, w, h)
        snapshot.pop()

    def do_snapshot(self, snapshot):
        if not self._renderer.is_realized():
            self._renderer.realize(self.get_native().get_surface())
        if self._image is None:
            self._image = _render(self._renderer, self._material, *self._SIZE)
        self._visible_image = (_render(self._renderer, self._blend, *self._SIZE)
                               if self.fading else self._image)
        if self._visible_image is not None:
            self._visible_image.snapshot(snapshot, self.get_width(), self.get_height())


class PlayerTransitions(Adw.Bin):
    """Animate a pair of immutable frames while keeping a single live widget tree."""

    _FEATHER = 54

    def __init__(self, child):
        super().__init__(child=child)
        # A newly created WidgetPaintable can be empty between queue_draw() and
        # paint. Keep one subscribed so it always owns the last presented scene.
        self._presented = Gtk.WidgetPaintable.new(self)
        self._pending = {}
        self._tick_id = None
        self._previous = self._frame = None
        self._drawer_finish = None
        self._live_drawer = False
        self.drawer_progress = 0.0
        self._stops = [_stop(0, 1), _stop(1, 0)]
        self.connect("unmap", lambda *_: self.finish())

    @property
    def moving(self):
        return self._tick_id is not None

    @property
    def changing_theme(self):
        return self._previous is not None

    @property
    def moving_drawer(self):
        return self._drawer_finish is not None

    def after_motion(self, key, callback, *, toggle=False):
        """Coalesce conflicting clicks without cutting the current animation short."""
        if toggle and key in self._pending:
            del self._pending[key]
        else:
            self._pending[key] = callback

    def _run_pending(self):
        if not self.moving:
            pending, self._pending = self._pending, {}
            for callback in pending.values():
                callback()
        return False

    def _can_animate(self):
        return self.get_mapped() and self.get_settings().props.gtk_enable_animations

    def _freeze(self, widget):
        """Keep the logical capture size even if the native surface resizes."""
        if widget is self:
            scene = self._presented.get_current_image()
            size = scene.get_intrinsic_width(), scene.get_intrinsic_height()
            draw = scene.snapshot
        else:
            size = widget.get_width(), widget.get_height()

            def draw(frame, width, height):
                self.snapshot_child(widget, frame)

        if min(size) <= 0:
            return None
        image = _render(self.get_native().get_renderer(), draw, *size, self.get_scale_factor())
        if image is None:
            return None
        # Never fit a 449px texture into the 206px allocation (or vice versa).
        # The outer clip controls visibility; the pixels keep their coordinates.
        return lambda snapshot: image.snapshot(snapshot, *size)

    def reveal_theme(self, swatch):
        """Start at the selected swatch, even when retargeted mid-transition."""
        if not self._can_animate():
            self.finish()
            return
        previous = self._freeze(self)
        if previous is None:
            self.finish()
            return
        w, h = self.get_width(), self.get_height()
        ok, rect = swatch.compute_bounds(self)
        x = rect.get_x() + rect.get_width() / 2 if ok and swatch.get_mapped() else w / 2
        y = rect.get_y() + rect.get_height() / 2 if ok and swatch.get_mapped() else 0
        self._previous = previous
        self._frame = None
        self._origin = Graphene.Point().init(x, y)
        self._radius = math.hypot(max(x, w - x), max(y, h - y))
        self._theme_progress = 0.0
        self._begin(380)

    def reveal_drawer(self, opened, compact_height, finish, *, live=False):
        """Resize once before opening or after closing. Reverse from the visible edge."""
        self._compact_height = compact_height
        self._drawer_finish = finish
        # Don't freeze an in-flight artwork blend and jump to its end on release.
        self._live_drawer = live
        if live:
            self._frame = None
        self._start, self._end = self.drawer_progress, float(opened)
        distance = abs(self._end - self._start)
        if not self._can_animate() or distance < 0.001:
            self.finish()
            return
        self._begin((280 if opened else 220) * distance)

    def _begin(self, duration_ms):
        self._timeline = _Timeline(duration_ms)
        self._prepare_ticks = 0
        self._waiting = self._drawer_finish is not None and self.get_height() <= self._compact_height
        if not self.moving:
            self.add_css_class("in-transition")
            self._tick_id = self.add_tick_callback(self._tick)
        self.queue_draw()

    def _tick(self, widget, clock):
        # Don't spend the animation budget on allocation, centering or first paint.
        if self._waiting or (self._frame is None and not self._live_drawer):
            self._prepare_ticks += 1
            if self._prepare_ticks > 12 or not self._can_animate():
                # A compositor may deny the resize or stop painting a hidden surface.
                self._tick_id = None
                self.finish()
                return False
            if self._waiting and self.get_height() > self._compact_height:
                self._waiting = False
            if not self._waiting:
                self.queue_draw()
            return True

        t = self._timeline.advance(clock.get_frame_time())
        if t >= 1 or not self._can_animate():
            self._tick_id = None
            self.finish()
            return False
        if self._drawer_finish:
            self.drawer_progress = self._start + (self._end - self._start) * (1 - (1 - t) ** 3)
        else:
            self._theme_progress = t * t * (3 - 2 * t)
        self.queue_draw()
        return True

    def finish(self):
        if self.moving:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = None
        self._previous = self._frame = None
        self._live_drawer = False
        self.remove_css_class("in-transition")
        if self._drawer_finish:
            self.drawer_progress = self._end
            finish, self._drawer_finish = self._drawer_finish, None
            finish()
        self.queue_draw()
        if self._pending:
            # Let the final layout and paint complete before the next capture.
            GLib.idle_add(self._run_pending)

    def do_snapshot(self, snapshot):
        if not self.moving:
            self.snapshot_child(self.get_child(), snapshot)
            return
        w, h = self.get_width(), self.get_height()
        if not self._waiting and not self._live_drawer and self._frame is None:
            self._frame = self._freeze(self.get_child())
        if self._previous is not None:
            snapshot.push_clip(Graphene.Rect().init(0, 0, w, h))
            if self._frame is None:
                self._previous(snapshot)
            else:
                self._snapshot_theme(snapshot, w, h)
            snapshot.pop()
            return
        bottom = self._compact_height + (h - self._compact_height) * self.drawer_progress
        clip = Gsk.RoundedRect()
        clip.init_from_rect(Graphene.Rect().init(0, 0, w, bottom), 28)
        snapshot.push_rounded_clip(clip)
        if self._frame is None:
            self.snapshot_child(self.get_child(), snapshot)
        else:
            self._frame(snapshot)
        snapshot.pop()

    def _reveal_radius(self):
        return max(1.0, (self._radius + self._FEATHER) * self._theme_progress)

    def theme_mix_at(self, x, y):
        """Match a live overlay's colour to the reveal at its position."""
        if not self.changing_theme:
            return 1.0
        if not hasattr(Gtk.Snapshot, "push_mask"):
            return self._theme_progress
        distance = math.hypot(x - self._origin.x, y - self._origin.y)
        return max(0.0, min(1.0, (self._reveal_radius() - distance) / self._FEATHER))

    def _snapshot_theme(self, snapshot, w, h):
        # A feathered edge reveals complete palettes, not grey-on-grey text.
        if not hasattr(snapshot, "push_mask"):  # GTK < 4.10
            snapshot.push_cross_fade(self._theme_progress)
            self._previous(snapshot)
            snapshot.pop()
            self._frame(snapshot)
            snapshot.pop()
            return
        radius = self._reveal_radius()
        x, y = self._origin.x, self._origin.y
        disc = Graphene.Rect().init(x - radius, y - radius, 2 * radius, 2 * radius)
        clip = Gsk.RoundedRect()
        clip.init_from_rect(disc, radius)
        snapshot.push_rounded_clip(clip)
        self._frame(snapshot)
        snapshot.pop()
        snapshot.push_mask(Gsk.MaskMode.INVERTED_ALPHA)
        snapshot.append_radial_gradient(Graphene.Rect().init(0, 0, w, h), self._origin,
                                        radius, radius, max(0, 1 - self._FEATHER / radius), 1, self._stops)
        snapshot.pop()
        self._previous(snapshot)
        snapshot.pop()
