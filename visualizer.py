"""Live equalizer painted above the player's cached transition frames."""
import math

from gi.repository import Graphene, Gsk, Gtk


class VisualizerWidget(Gtk.Widget):
    BAR_WIDTH = 3
    GAP = 2
    HEIGHT = 16
    FREQUENCIES = (2.6, 4.2, 5.5, 3.4, 6.2)
    PHASES = (0.0, 1.3, 2.7, 4.1, 0.8)

    def __init__(self, num_bars=5):
        super().__init__(can_target=False)
        # Only the empty slot participates in toolbar layout and snapshots.
        # Changing a bar height never requests a new window allocation.
        width = num_bars * (self.BAR_WIDTH + self.GAP) - self.GAP
        self.slot = Gtk.Box(width_request=width, height_request=self.HEIGHT,
                            valign=Gtk.Align.CENTER)
        self.slot.add_css_class("eq-container")
        self.slot.add_css_class("paused")
        self.slot.connect("map", lambda *_: self.queue_draw())
        self.slot.connect("unmap", lambda *_: self.queue_draw())
        self.current_heights = [3.0] * num_bars
        self.is_playing = False
        self.t = 0.0
        self._last_color = self._from_color = None
        self._theme_mix = None
        self.add_tick_callback(self._on_tick)

    def set_playing(self, playing):
        if playing == self.is_playing:
            return
        self.is_playing = playing
        if playing:
            self.slot.remove_css_class("paused")
        else:
            self.slot.add_css_class("paused")
        self.queue_draw()

    def start(self):
        self.set_playing(True)

    def stop(self):
        self.set_playing(False)

    def reveal_theme(self, mix_at):
        self._from_color = self._last_color
        self._theme_mix = mix_at
        self.queue_draw()

    def _on_tick(self, widget, clock):
        if not self.slot.get_mapped():
            return True
        if not self.is_playing and self._theme_mix is None and all(h == 3 for h in self.current_heights):
            return True
        if self.is_playing:
            self.t += 0.055
        for i, height in enumerate(self.current_heights):
            if self.is_playing:
                index = i % len(self.FREQUENCIES)
                phase = self.t * self.FREQUENCIES[index] + self.PHASES[index]
                target = 3.5 + (0.5 + 0.5 * math.sin(phase)) * 11.5
                height += (target - height) * 0.32
            else:
                height = 3.0 if height < 3.1 else height + (3.0 - height) * 0.25
            self.current_heights[i] = height
        self.queue_draw()
        return True

    def do_snapshot(self, snapshot):
        if not self.slot.get_mapped():
            return
        ok, rect = self.slot.compute_bounds(self)
        if not ok:
            return
        x = rect.get_x()
        center_y = rect.get_y() + rect.get_height() / 2
        color = self.slot.get_style_context().get_color()
        if self._theme_mix is not None:
            mix = self._theme_mix(x + rect.get_width() / 2, center_y)
            if mix >= 1 or self._from_color is None:
                self._theme_mix = self._from_color = None
            else:
                for channel in ("red", "green", "blue", "alpha"):
                    start = getattr(self._from_color, channel)
                    setattr(color, channel, start + (getattr(color, channel) - start) * mix)
        self._last_color = color
        bottom = center_y + self.HEIGHT / 2
        for value in self.current_heights:
            height = round(value)
            bounds = Graphene.Rect().init(x, bottom - height, self.BAR_WIDTH, height)
            clip = Gsk.RoundedRect()
            clip.init_from_rect(bounds, self.BAR_WIDTH / 2)
            snapshot.push_rounded_clip(clip)
            snapshot.append_color(color, bounds)
            snapshot.pop()
            x += self.BAR_WIDTH + self.GAP
