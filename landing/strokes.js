// Each sample is a list of strokes in a square workspace.
export const samples = [
  [[[47,17],[33,22],[25,42],[25,62],[31,77],[48,83],[62,79],[72,66],[76,43],[72,25],[59,16],[47,17]]],
  [[[36,33],[53,17],[52,84]]],
  [[[23,32],[31,21],[47,15],[62,17],[74,28],[74,39],[62,52],[25,80],[76,80]]],
  [[[27,26],[43,16],[60,16],[70,25],[69,34],[60,43],[45,47],[63,49],[74,58],[74,68],[65,80],[45,84],[30,80],[24,73]]],
  [[[49,17],[22,60],[79,60]],[[62,19],[61,84]]],
  [[[73,18],[31,18],[27,45],[44,42],[61,44],[73,54],[75,67],[65,80],[48,84],[30,81],[24,75]]],
  [[[66,15],[55,17],[38,30],[26,52],[26,69],[36,80],[54,84],[68,79],[75,63],[69,51],[58,45],[43,46],[27,57]]],
  [[[21,24],[34,20],[55,19],[78,20],[65,39],[53,59],[44,82]]],
  [[[49,47],[32,37],[29,26],[37,18],[52,15],[65,19],[71,28],[66,39],[49,47],[29,59],[25,69],[33,79],[49,84],[64,80],[74,70],[71,59],[49,47]]],
  [[[71,37],[65,23],[55,17],[42,16],[29,22],[22,36],[25,47],[36,54],[53,53],[67,44],[72,30],[71,53],[62,71],[44,84]]]
]

// Center and scale each drawing, then rasterize it on the model's 8 × 8 grid.
export function pixels(strokes, radius = 1.12) {
  const points = strokes.flat()
  if (points.length < 2) return null
  let left = Infinity, right = -Infinity, top = Infinity, bottom = -Infinity
  for (const [x,y] of points) {
    left = Math.min(x, left)
    right = Math.max(x, right)
    top = Math.min(y, top)
    bottom = Math.max(y, bottom)
  }
  if (Math.max(right-left, bottom-top) < 5) return null
  const sy = Math.min(6.5 / (bottom-top), 6.5 / (right-left))
  const sx = Math.min(sy * 1.3, 4.4 / (right-left))
  const cx = (right+left)/2, cy = (bottom+top)/2
  const bitmap = new Float32Array(64)
  for (const stroke of strokes) {
    for (let k = 1; k < stroke.length; k++) {
      const x = (stroke[k-1][0]-cx)*sx + 3.5
      const y = (stroke[k-1][1]-cy)*sy + 3.5
      const dx = (stroke[k][0]-stroke[k-1][0])*sx
      const dy = (stroke[k][1]-stroke[k-1][1])*sy
      for (let i = 0; i < 64; i++) {
        const a = i%8 - x, b = (i >> 3) - y
        const t = Math.max(0, Math.min(1,(a*dx+b*dy)/(dx*dx+dy*dy || 1)))
        const ink = Math.min(1, radius - Math.sqrt((a-t*dx)**2 + (b-t*dy)**2))
        bitmap[i] = Math.max(bitmap[i], ink)
      }
    }
  }
  return bitmap
}

export function predict(strokes, model) {
  let values = pixels(strokes)
  if (!values) return '–'
  for (const [layer, weights] of model.entries()) {
    values = weights.map(row => {
      let total = row[values.length]
      for (let i = 0; i < values.length; i++) total += values[i] * row[i]
      return layer === 0 ? Math.max(0, total) : total
    })
  }
  return String(values.indexOf(Math.max(...values)))
}
