/**
 * NoiseIndicator — shows the signal-to-noise ratio and noise level
 * classification for a single chart data point or an entire column.
 */

import type { ChartDataPoint } from "../../lib/chartData";

interface NoiseIndicatorProps {
  point: ChartDataPoint;
  className?: string;
}

function snrColor(snr: number, noiseDominates: boolean): { badge: string; label: string } {
  if (noiseDominates) return { badge: "text-red-700 bg-red-100 border-red-300 font-bold", label: "text-red-600 bg-red-50 border-red-200" };
  if (snr < 3) return { badge: "text-amber-700 bg-amber-100 border-amber-300 font-bold", label: "text-amber-600 bg-amber-50 border-amber-200" };
  if (snr < 10) return { badge: "text-yellow-700 bg-yellow-100 border-yellow-300 font-bold", label: "text-yellow-600 bg-yellow-50 border-yellow-200" };
  return { badge: "text-green-800 bg-green-100 border-green-300 font-bold", label: "text-green-700 bg-green-50 border-green-200" };
}

function noiseLevelLabel(level: string): string {
  switch (level) {
    case "low": return "Low noise";
    case "medium": return "Medium noise";
    case "high": return "High noise";
    case "dominated": return "Noise dominated";
    default: return level;
  }
}

export function NoiseIndicator({ point, className = "" }: NoiseIndicatorProps) {
  const { badge, label } = snrColor(point.snr, point.noiseDominates);

  return (
    <div className={`flex items-center gap-1.5 ${className}`}>
      <span
        className={`text-xs font-mono border rounded-md px-2 py-0.5 shadow-sm ${badge}`}
        title={`Signal-to-noise ratio: ${point.snr.toFixed(2)}`}
      >
        SNR {point.snr >= 100 ? "≥100" : point.snr.toFixed(1)}
      </span>
      <span
        className={`text-xs border rounded-md px-2 py-0.5 ${label}`}
        title={`Noise level classification: ${point.noiseLevel}`}
      >
        {noiseLevelLabel(point.noiseLevel)}
      </span>
    </div>
  );
}
