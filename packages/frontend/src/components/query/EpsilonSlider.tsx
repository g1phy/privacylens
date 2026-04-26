import * as RadixSlider from "@radix-ui/react-slider";
import { epsilonBin, showBinWarning, EPSILON_BINS } from "../../lib/queryDraft";

interface EpsilonSliderProps {
  value: number;
  onChange: (value: number) => void;
  remainingBudget: number | null;
}

function epsilonZoneColor(eps: number): string {
  if (eps <= 1.0) return "text-amber-600";
  if (eps <= 5.0) return "text-yellow-600";
  return "text-green-600";
}

function epsilonZoneLabel(eps: number): string {
  if (eps <= 1.0) return "High Noise";
  if (eps <= 5.0) return "Useful for Analytics";
  return "Low Noise";
}

// Slider minimum is 0.6, NOT 0.05 — anything below the first accepted bin
// (1.0) snaps up to 1.0 anyway, but allowing the user to drag down to 0.05
// means they can stage a value (0.1, 0.5) the backend would reject before
// snapping kicks in via the bin-warning text. 0.6 is the smallest value
// that still snaps to a non-rejected bin, with a small visual margin so
// the bin-warning copy ("ε=0.6 will use bin ε=1") is reachable.
const EPS_MIN = 0.6;
const EPS_MAX = 10.0;

export function EpsilonSlider({ value, onChange, remainingBudget }: EpsilonSliderProps) {
  const binned = epsilonBin(value);
  const binWarning = showBinWarning(value);
  const exceedsBudget = remainingBudget !== null && value > remainingBudget;

  // Map epsilon to slider position [0, 100] on log scale
  const toSliderPos = (eps: number) =>
    ((Math.log(eps) - Math.log(EPS_MIN)) / (Math.log(EPS_MAX) - Math.log(EPS_MIN))) * 100;
  const fromSliderPos = (pos: number) =>
    Math.exp(Math.log(EPS_MIN) + (pos / 100) * (Math.log(EPS_MAX) - Math.log(EPS_MIN)));

  const sliderPos = toSliderPos(value);

  const handleChange = (values: number[]) => {
    const raw = fromSliderPos(values[0]);
    // Round to 2 decimal places
    onChange(Math.round(raw * 100) / 100);
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <label className="text-sm font-medium text-gray-700">
          Privacy Budget (ε)
        </label>
        <span className={`text-sm font-semibold ${epsilonZoneColor(value)}`}>
          ε = {value.toFixed(2)} — {epsilonZoneLabel(value)}
        </span>
      </div>

      <div className="flex items-center gap-2 text-xs text-gray-400">
        <span>Strong Privacy</span>
        <div className="flex-1" />
        <span>High Accuracy</span>
      </div>

      <RadixSlider.Root
        className="relative flex items-center select-none touch-none w-full h-5"
        min={0}
        max={100}
        step={0.5}
        value={[sliderPos]}
        onValueChange={handleChange}
      >
        <RadixSlider.Track className="bg-gray-200 relative grow rounded-full h-1.5">
          <RadixSlider.Range className="absolute bg-blue-500 rounded-full h-full" />
        </RadixSlider.Track>
        <RadixSlider.Thumb
          className="block w-4 h-4 bg-white border-2 border-blue-500 rounded-full shadow hover:bg-blue-50 focus:outline-none focus:ring-2 focus:ring-blue-400"
          aria-label="Epsilon value"
        />
      </RadixSlider.Root>

      <div className="flex justify-between text-xs text-gray-400">
        {EPSILON_BINS.map((b) => (
          <button
            key={b}
            type="button"
            onClick={() => onChange(b)}
            className="hover:text-blue-500 transition-colors"
          >
            {b}
          </button>
        ))}
      </div>

      {binWarning && (
        <p className="text-xs text-amber-600 bg-amber-50 border border-amber-200 rounded px-2 py-1">
          ⚠ ε={value} will use bin ε={binned} (slightly less private than
          requested).
        </p>
      )}

      {exceedsBudget && (
        <p className="text-xs text-red-600 bg-red-50 border border-red-200 rounded px-2 py-1">
          ✗ ε={value} exceeds your remaining budget ({remainingBudget?.toFixed(3)}ε).
        </p>
      )}
    </div>
  );
}
