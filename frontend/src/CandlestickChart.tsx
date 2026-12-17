import { useEffect, useRef } from 'react'
import {
  CandlestickSeries, ColorType, createChart, createSeriesMarkers, CrosshairMode,
  HistogramSeries, LineSeries, LineStyle, type SeriesMarker, type Time,
} from 'lightweight-charts'

type Candle = { date: string; open: string; high: string; low: string; close: string; volume: string }
type Annotation = { pattern: 'VCP' | 'BULL_FLAG'; evidence: Record<string, unknown> }
type RecordValue = Record<string, unknown>

function record(value: unknown): RecordValue {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as RecordValue : {}
}

function number(value: unknown): number | null {
  if (value === null || value === undefined || value === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

function markerDate(time: Time): string {
  if (time && typeof time === 'object') {
    const day = time as { year: number; month: number; day: number }
    return `${day.year}-${String(day.month).padStart(2, '0')}-${String(day.day).padStart(2, '0')}`
  }
  return String(time)
}

function chartTime(value: string): Time {
  const [year, month, day] = value.split('-').map(Number)
  return { year, month, day }
}

export function CandlestickChart({ candles, annotation }: { candles: Candle[]; annotation?: Annotation }) {
  const host = useRef<HTMLDivElement>(null)
  const valid = candles.every((candle, index) => {
    const prices = [candle.open, candle.high, candle.low, candle.close].map(Number)
    return prices.every(Number.isFinite) && Number.isFinite(Number(candle.volume)) && Number(candle.volume) >= 0
      && Number(candle.high) >= Math.max(Number(candle.open), Number(candle.close))
      && Number(candle.low) <= Math.min(Number(candle.open), Number(candle.close))
      && (!index || candle.date > candles[index - 1].date)
  })

  useEffect(() => {
    const element = host.current
    if (!element || !candles.length || !valid) return
    const chart = createChart(element, {
      width: element.clientWidth,
      height: 410,
      layout: { background: { type: ColorType.Solid, color: '#ffffff' }, textColor: '#59656e', attributionLogo: true },
      grid: { vertLines: { color: '#eef0f1' }, horzLines: { color: '#eef0f1' } },
      rightPriceScale: { borderColor: '#e5e8e9' },
      timeScale: { borderColor: '#e5e8e9' },
      crosshair: { mode: CrosshairMode.Normal },
    })
    const volumePane = chart.addPane(true)
    volumePane.setStretchFactor(0.24)
    const price = chart.addSeries(CandlestickSeries, {
      upColor: '#3a9a73', downColor: '#d57064', wickUpColor: '#3a9a73', wickDownColor: '#d57064',
      borderVisible: false,
    })
    const times = candles.map(candle => chartTime(candle.date))
    price.setData(candles.map((candle, index) => ({
      time: times[index], open: Number(candle.open), high: Number(candle.high),
      low: Number(candle.low), close: Number(candle.close),
    })))
    const volume = volumePane.addSeries(HistogramSeries, { priceFormat: { type: 'volume' }, priceScaleId: '' })
    volume.setData(candles.map((candle, index) => ({
      time: times[index], value: Number(candle.volume),
      color: Number(candle.close) >= Number(candle.open) ? '#9ac9b4' : '#e5aaa3',
    })))
    const evidence = record(annotation?.evidence)
    const geometry = record(evidence.geometry)
    const markers: SeriesMarker<Time>[] = []
    const addMarker = (index: unknown, text: string, color: string, position: 'aboveBar' | 'belowBar' = 'aboveBar') => {
      const point = number(index)
      if (point === null || !Number.isInteger(point) || point < 0 || point >= candles.length) return
      markers.push({ time: times[point], position, color, shape: 'circle', text })
    }
    if (annotation?.pattern === 'VCP') {
      addMarker(geometry.base_start, 'Base', '#b3944e')
      const contractions = Array.isArray(geometry.contractions) ? geometry.contractions : []
      contractions.forEach((item, index) => {
        const leg = record(item)
        addMarker(leg.high_index, `C${index + 1} high`, '#b3944e')
        addMarker(leg.low_index, `C${index + 1} low`, '#967a3d', 'belowBar')
        addMarker(leg.recovery_index, `C${index + 1} recover`, '#c8ae70')
      })
      const shelf = record(geometry.shelf)
      const shelfTouches = Array.isArray(shelf.touch_indices) ? shelf.touch_indices : []
      shelfTouches.forEach((point, index) => addMarker(point, `Shelf ${index + 1}`, '#b3944e'))
    } else if (annotation?.pattern === 'BULL_FLAG') {
      addMarker(geometry.pole_start, 'Pole start', '#b3944e', 'belowBar')
      addMarker(geometry.pole_end, 'Pole end', '#b3944e')
      addMarker(geometry.flag_start, 'Flag start', '#967a3d', 'belowBar')
      addMarker(geometry.flag_end, 'Flag end', '#967a3d')
      const flagStart = number(geometry.flag_start)
      for (const [key, color] of [['upper_by_bar', '#b3944e'], ['lower_by_bar', '#6c9e88']] as const) {
        const values = Array.isArray(geometry[key]) ? geometry[key] as unknown[] : []
        if (flagStart === null) continue
        const line = chart.addSeries(LineSeries, {
          color, lineWidth: 1, lineStyle: LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false,
        })
        line.setData(values.flatMap((value, index) => {
          const barIndex = flagStart + index
          const y = number(value)
          return barIndex < candles.length && y !== null ? [{ time: times[barIndex], value: y }] : []
        }))
      }
    }
    createSeriesMarkers(price, markers.sort((left, right) => markerDate(left.time).localeCompare(markerDate(right.time))))
    for (const [key, title, color] of [
      ['pivot', 'Pivot', '#b3944e'], ['support', 'Support / invalidation', '#6c9e88'],
    ] as const) {
      const value = number(geometry[key])
      if (value !== null && value > 0) price.createPriceLine({
        price: value, title, color, lineWidth: 1, lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
      })
    }
    chart.timeScale().fitContent()
    const resize = new ResizeObserver(entries => {
      const width = Math.floor(entries[0]?.contentRect.width ?? 0)
      if (width > 0) {
        chart.applyOptions({ width })
        chart.timeScale().fitContent()
      }
    })
    resize.observe(element)
    return () => { resize.disconnect(); chart.remove() }
  }, [candles, valid, annotation])

  return valid
    ? <div className="chart-host" ref={host} role="img" aria-label={`${candles.length} stored daily candles with volume`} />
    : <div className="empty chart-empty">This stored series has invalid or duplicate candle dates and is not charted.</div>
}
