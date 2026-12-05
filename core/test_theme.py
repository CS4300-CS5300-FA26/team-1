"""Checks on the global theme (core/static/core/css/theme.css) and the header that loads it.

The colour checks read the tokens straight from the stylesheet, so changing a token to one that fails WCAG 2.2 AA
contrast (1.4.3 text, 1.4.11 controls) fails here before it reaches a page. The motion checks keep every animation
behind the reduced-motion preference (2.3.3).
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

THEME_CSS = Path(settings.BASE_DIR) / 'core' / 'static' / 'core' / 'css' / 'theme.css'

TEXT = 4.5  # 1.4.3 normal text
NON_TEXT = 3.0  # 1.4.11 control boundaries and focus indicators

# (foreground token, background token, minimum ratio). Checked in light and in dark mode.
TOKEN_PAIRS = [
    ('--color-text', '--color-bg', TEXT),
    ('--color-text', '--color-surface', TEXT),
    ('--color-text', '--color-surface-raised', TEXT),
    ('--color-text', '--color-primary-soft', TEXT),
    ('--color-text-muted', '--color-bg', TEXT),
    ('--color-text-muted', '--color-surface', TEXT),
    ('--color-text-muted', '--color-surface-raised', TEXT),
    ('--color-primary', '--color-bg', TEXT),
    ('--color-primary', '--color-surface', TEXT),
    ('--color-primary', '--color-surface-raised', TEXT),
    ('--color-primary', '--color-primary-soft', TEXT),
    ('--color-primary-hover', '--color-surface', TEXT),
    ('--color-on-primary', '--color-primary', TEXT),
    ('--color-accent', '--color-surface', TEXT),
    ('--color-accent', '--color-accent-bg', TEXT),
    ('--color-accent', '--color-surface-raised', TEXT),
    ('--color-success', '--color-surface', TEXT),
    ('--color-danger', '--color-surface', TEXT),
    ('--color-danger', '--color-danger-bg', TEXT),
    ('--color-success', '--color-success-bg', TEXT),
    ('--color-warning', '--color-warning-bg', TEXT),
    ('--color-info', '--color-info-bg', TEXT),
    ('--color-border-strong', '--color-surface', NON_TEXT),
    ('--color-border-strong', '--color-bg', NON_TEXT),
    ('--color-border-strong', '--color-surface-raised', NON_TEXT),
    ('--color-focus', '--color-bg', NON_TEXT),
    ('--color-focus', '--color-surface', NON_TEXT),
    ('--color-inverse-text', '--color-inverse-bg', TEXT),
]

# Gradients that carry --color-on-brand text: every stop must pass against it.
TEXT_GRADIENTS = ['--gradient-brand', '--gradient-brand-hover', '--gradient-accent', '--gradient-warm']

HEX = re.compile(r'#[0-9a-fA-F]{6}\b')


def _luminance(hex_colour):
    channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a, b):
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _block(css, opener):
    """The text inside the `{...}` that follows `opener` (brace-matched)."""
    start = css.index(opener)
    depth = 0
    for index in range(css.index('{', start), len(css)):
        if css[index] == '{':
            depth += 1
        elif css[index] == '}':
            depth -= 1
            if depth == 0:
                return css[css.index('{', start) + 1 : index]
    raise AssertionError(f'Unclosed block after {opener!r}')


def _tokens(block):
    # Multi-line values (layered gradients) are indented differently in each block, so compare them on one line.
    return {name: ' '.join(value.split()) for name, value in re.findall(r'(--[\w-]+)\s*:\s*([^;]+);', block)}


def _strip_comments(css):
    return re.sub(r'/\*.*?\*/', '', css, flags=re.DOTALL)


class ThemeTokenContrastTests(SimpleTestCase):
    css: str
    light: dict[str, str]
    dark: dict[str, str]
    dark_media: dict[str, str]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        css = _strip_comments(THEME_CSS.read_text(encoding='utf-8'))
        cls.css = css
        cls.light = _tokens(_block(css, ':root {'))
        cls.dark = {**cls.light, **_tokens(_block(css, ':root[data-theme="dark"]'))}
        cls.dark_media = {
            **cls.light,
            **_tokens(_block(_block(css, '@media (prefers-color-scheme: dark)'), ':root:not([data-theme="light"])')),
        }

    def test_both_dark_blocks_define_the_same_tokens(self):
        # The OS-dark block and the toggle's dark block must stay in sync (see the comment in theme.css).
        self.assertEqual(self.dark, self.dark_media)

    def test_token_pairs_meet_wcag_contrast_in_both_modes(self):
        for mode, tokens in (('light', self.light), ('dark', self.dark)):
            for foreground, background, minimum in TOKEN_PAIRS:
                with self.subTest(mode=mode, pair=(foreground, background)):
                    ratio = contrast(tokens[foreground], tokens[background])
                    self.assertGreaterEqual(ratio, minimum, f'{foreground} on {background} is {ratio:.2f}:1')

    def test_every_gradient_stop_under_white_text_passes(self):
        for mode, tokens in (('light', self.light), ('dark', self.dark)):
            on_brand = tokens['--color-on-brand']
            for gradient in TEXT_GRADIENTS:
                stops = HEX.findall(tokens[gradient])
                self.assertGreaterEqual(len(stops), 2, gradient)
                for stop in stops:
                    with self.subTest(mode=mode, gradient=gradient, stop=stop):
                        self.assertGreaterEqual(contrast(on_brand, stop), TEXT)

    def test_gradient_text_stops_pass_on_the_page_and_cards(self):
        for mode, tokens in (('light', self.light), ('dark', self.dark)):
            for stop in HEX.findall(tokens['--gradient-text']):
                for surface in ('--color-bg', '--color-surface'):
                    with self.subTest(mode=mode, stop=stop, surface=surface):
                        self.assertGreaterEqual(contrast(stop, tokens[surface]), TEXT)


class ThemeMotionTests(SimpleTestCase):
    """Animations and movement only happen when the user hasn't asked for reduced motion."""

    css: str
    motion_block: str

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.css = _strip_comments(THEME_CSS.read_text(encoding='utf-8'))
        cls.motion_block = _block(cls.css, '@media (prefers-reduced-motion: no-preference)')

    def test_animations_are_only_declared_inside_the_no_preference_block(self):
        outside = self.css.replace(self.motion_block, '')
        self.assertNotRegex(outside, r'\banimation\s*:')
        self.assertRegex(self.motion_block, r'\banimation\s*:')

    def test_transitions_are_only_declared_inside_motion_blocks(self):
        reduced = _block(self.css, '@media (prefers-reduced-motion: reduce)')
        outside = self.css.replace(self.motion_block, '').replace(reduced, '')
        self.assertNotRegex(outside, r'\btransition\s*:')

    def test_only_loading_indicators_loop(self):
        loops = re.findall(r'animation\s*:[^;]*infinite', self.motion_block)
        self.assertEqual(len(loops), 1)
        # The Spotify pill's 'checking' pulse; e2e/test_spotify.py reads this keyframe name in the browser.
        self.assertIn('connection-pulse', loops[0])
        self.assertIn('@keyframes connection-pulse', self.css)

    def test_reduced_motion_safety_net_is_kept(self):
        reduced = _block(self.css, '@media (prefers-reduced-motion: reduce)')
        self.assertIn('animation-duration: 0.01ms !important', reduced)
        self.assertIn('transition-duration: 0.01ms !important', reduced)

    def test_hidden_attribute_beats_component_display_rules(self):
        self.assertIn('[hidden] { display: none !important; }', self.css)


class HeaderTests(TestCase):
    def test_menu_button_controls_the_main_nav_and_starts_hidden(self):
        response = self.client.get(reverse('login'))
        self.assertContains(response, 'aria-controls="site-nav"')
        self.assertContains(response, 'id="site-nav" aria-label="Main"')
        # Hidden until theme.js runs, so it never shows when it can't work.
        self.assertRegex(response.content.decode(), r'<button[^>]*data-nav-toggle hidden>')

    def test_pages_set_a_theme_colour_for_each_mode(self):
        response = self.client.get(reverse('login'))
        self.assertContains(
            response, '<meta name="theme-color" content="#f5f6fb" media="(prefers-color-scheme: light)">'
        )
        self.assertContains(
            response, '<meta name="theme-color" content="#0b0e17" media="(prefers-color-scheme: dark)">'
        )
