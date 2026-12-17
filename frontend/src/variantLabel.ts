const labels: Record<string, string> = {
  horizontal_resistance: 'Horizontal resistance',
  lower_local_pivot: 'Lower local pivot',
  horizontal_rectangle: 'Horizontal flag',
  mild_descending_channel: 'Descending flag',
}

export function variantLabel(variant: string | null | undefined): string {
  if (typeof variant !== 'string' || !variant) return 'Variant unavailable'
  return labels[variant] ?? variant.replaceAll('_', ' ')
}
