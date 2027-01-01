"""Frame-clock transitions for the player, without per-frame layout or CSS reloads."""
import math

from gi.repository import Adw, Gdk, Graphene, Gsk, Gtk


def _stop(offset, alpha):
    colour = Gdk.RGBA()
    colour.alpha = alpha
    stop = Gsk.ColorStop()
    stop.offset, stop.color = offset, colour
    return stop


class PlayerTransitions(Adw.Bin):
    """Animate a pair of immutable frames while keeping a single live widget tree."""

    def __init__(self, child):
        super().__init__(child=child)
        self._tick_id = None
        self._previous = self._frame = None
        self._drawer_finish = None
        self.drawer_progress = 0.0
        self._stops = [_stop(0, 1), _stop(1, 0)]
        self.connect("unmap", lambda *_: self.finish())

    @property
    def moving(self):
        return self._tick_id is not None

    def _can_animate(self):
        return self.get_mapped() and self.get_settings().props.gtk_enable_animations

    def _freeze(self, widget):
        """Rasterize once, at device resolution, including the artwork blur."""
        w, h = self.get_width(), self.get_height()
        scale = self.get_scale_factor()

        def capture(factor):
            frame = Gtk.Snapshot.new()
            frame.scale(factor, factor)
            if widget is self:
                Gtk.WidgetPaintable.new(self).snapshot(frame, w, h)
            else:
                self.snapshot_child(widget, frame)
            return frame

        try:
            node = capture(scale).to_node()
        except (TypeError, ValueError):  # Some PyGObject builds cannot marshal GskRenderNode.
            return capture(1).to_paintable(Graphene.Size().init(w, h))
        if node is None:
            return None
        return self.get_native().get_renderer().render_texture(
            node, Graphene.Rect().init(0, 0, w * scale, h * scale))

    def reveal_theme(self, swatch):
        """Start at the selected swatch, even when retargeted mid-transition."""
        if not self._can_animate() or self._drawer_finish:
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

    def reveal_drawer(self, opened, compact_height, finish):
        """Resize once before opening or after closing. Reverse from the visible edge."""
        if self._previous is not None:
            self.finish()
        self._compact_height = compact_height
        self._drawer_finish = finish
        self._start, self._end = self.drawer_progress, float(opened)
        distance = abs(self._end - self._start)
        if not self._can_animate() or distance < 0.001:
            self.finish()
            return
        self._begin((280 if opened else 220) * distance)

    def _begin(self, duration_ms):
        self._duration_us = duration_ms * 1000
        self._last_frame = None
        self._elapsed_us = 0
        self._prepare_ticks = 0
        self._waiting = self._drawer_finish is not None and self.get_height() <= self._compact_height
        if not self.moving:
            self.add_css_class("in-transition")
            self._tick_id = self.add_tick_callback(self._tick)
        self.queue_draw()

    def _tick(self, widget, clock):
        # Don't spend the animation budget on allocation, centering or first paint.
        if self._frame is None:
            self._prepare_ticks += 1
            if self._prepare_ticks > 12 or not self._can_animate():
                # A compositor may deny the resize or stop painting a hidden surface.
                self._tick_id = None
                self.finish()
                return False
            if self._waiting and self.get_height() > self._compact_height:
                self._waiting = False
                self.queue_draw()
            return True

        now = clock.get_frame_time()
        if self._last_frame is not None:
            # A missed frame (e.g. first GL shader compilation) must not skip the reveal.
            self._elapsed_us += min(33_333, max(0, now - self._last_frame))
        self._last_frame = now
        t = self._elapsed_us / self._duration_us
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
        self.remove_css_class("in-transition")
        if self._drawer_finish:
            self.drawer_progress = self._end
            finish, self._drawer_finish = self._drawer_finish, None
            finish()
        self.queue_draw()

    def do_snapshot(self, snapshot):
        if not self.moving:
            self.snapshot_child(self.get_child(), snapshot)
            return
        w, h = self.get_width(), self.get_height()
        if not self._waiting and self._frame is None:
            self._frame = self._freeze(self.get_child())
        if self._previous is not None:
            if self._frame is None:
                self._previous.snapshot(snapshot, w, h)
            else:
                self._snapshot_theme(snapshot, w, h)
            return
        bottom = self._compact_height + (h - self._compact_height) * self.drawer_progress
        clip = Gsk.RoundedRect()
        clip.init_from_rect(Graphene.Rect().init(0, 0, w, bottom), 28)
        snapshot.push_rounded_clip(clip)
        if self._frame is None:
            self.snapshot_child(self.get_child(), snapshot)
        else:
            self._frame.snapshot(snapshot, w, h)
        snapshot.pop()

    def _snapshot_theme(self, snapshot, w, h):
        # A feathered edge reveals complete palettes, not grey-on-grey text.
        if not hasattr(snapshot, "push_mask"):  # GTK < 4.10
            snapshot.push_cross_fade(self._theme_progress)
            self._previous.snapshot(snapshot, w, h)
            snapshot.pop()
            self._frame.snapshot(snapshot, w, h)
            snapshot.pop()
            return
        feather = 54
        radius = max(1.0, (self._radius + feather) * self._theme_progress)
        x, y = self._origin.x, self._origin.y
        disc = Graphene.Rect().init(x - radius, y - radius, 2 * radius, 2 * radius)
        clip = Gsk.RoundedRect()
        clip.init_from_rect(disc, radius)
        snapshot.push_rounded_clip(clip)
        self._frame.snapshot(snapshot, w, h)
        snapshot.pop()
        snapshot.push_mask(Gsk.MaskMode.INVERTED_ALPHA)
        snapshot.append_radial_gradient(Graphene.Rect().init(0, 0, w, h), self._origin,
                                        radius, radius, max(0, 1 - feather / radius), 1, self._stops)
        snapshot.pop()
        self._previous.snapshot(snapshot, w, h)
        snapshot.pop()
