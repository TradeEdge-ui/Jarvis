/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Inter", "system-ui", "-apple-system", "Segoe UI", "Roboto", "sans-serif"],
        mono: ["'JetBrains Mono'", "ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      colors: {
        ink: { 950: "#03050a", 900: "#060912", 850: "#0a0f1c", 800: "#0d1424", 700: "#131c31", 600: "#1b2742" },
        cyan: { glow: "#22d3ee" },
      },
      boxShadow: {
        glow: "0 0 0 1px rgba(34,211,238,.25), 0 0 24px -4px rgba(34,211,238,.35)",
        "glow-rose": "0 0 0 1px rgba(244,63,94,.4), 0 0 28px -4px rgba(244,63,94,.55)",
        panel: "0 1px 0 0 rgba(255,255,255,.04) inset, 0 20px 40px -24px rgba(0,0,0,.8)",
      },
      keyframes: {
        pulseRing: { "0%": { transform: "scale(.8)", opacity: ".8" }, "100%": { transform: "scale(2.2)", opacity: "0" } },
        shimmer: { "0%": { backgroundPosition: "-400px 0" }, "100%": { backgroundPosition: "400px 0" } },
        float: { "0%,100%": { transform: "translateY(0)" }, "50%": { transform: "translateY(-4px)" } },
        spinSlow: { to: { transform: "rotate(360deg)" } },
        flashUp: { "0%": { backgroundColor: "rgba(52,211,153,.25)" }, "100%": { backgroundColor: "transparent" } },
        flashDown: { "0%": { backgroundColor: "rgba(251,113,133,.25)" }, "100%": { backgroundColor: "transparent" } },
      },
      animation: {
        "pulse-ring": "pulseRing 1.8s cubic-bezier(.2,.6,.4,1) infinite",
        shimmer: "shimmer 1.6s linear infinite",
        float: "float 4s ease-in-out infinite",
        "spin-slow": "spinSlow 14s linear infinite",
        "flash-up": "flashUp .9s ease-out",
        "flash-down": "flashDown .9s ease-out",
      },
    },
  },
  plugins: [],
};
