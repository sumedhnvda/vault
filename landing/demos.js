// Both images are saved Vault outputs. The range changes only the visible portion.
const wipe = document.querySelector('#wipe')
const output = document.querySelector('output[for="wipe"]')
function compare() {
  const value = wipe.valueAsNumber
  wipe.parentElement.style.setProperty('--reveal', value + '%')
  wipe.setAttribute('aria-valuetext', value + '% result, ' + (100 - value) + '% original')
  output.value = value + '%'
}
wipe.addEventListener('input', compare)
compare()

// Mark the chapter at the middle of the viewport, including the full pinned section.
const navigation = new Map([...document.querySelectorAll('.nav__link[href^="#"]')]
  .map(link => [document.querySelector(link.hash), link]))
if ('IntersectionObserver' in window) {
  let observer
  function observeChapters() {
    observer?.disconnect()
    const inset = Math.floor(window.innerHeight / 2) - 1
    observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        const link = navigation.get(entry.target)
        if (entry.isIntersecting) link.setAttribute('aria-current', 'location')
        else link.removeAttribute('aria-current')
      }
    }, { rootMargin: `-${inset}px 0px` })
    for (const section of navigation.keys()) observer.observe(section)
  }
  observeChapters()
  window.addEventListener('resize', observeChapters)
}

import model from './digit-weights.js'
import { samples, predict, pixels } from './strokes.js'

const pad = document.querySelector('#pad')
const ink = document.querySelector('#ink')
const answer = document.querySelector('#answer')
const matrix = document.querySelector('#matrix')
const cells = Array.from({length: 64}, () => matrix.appendChild(document.createElement('i')))
let example = 7
let drawing = samples[example]
let replaceSample = true
let pointer = null
function paint() {
  ink.setAttribute('d', drawing.map(stroke => 'M' + stroke.join('L')).join(' '))
}
function recognize() {
  const bitmap = pixels(drawing)
  cells.forEach((cell, i) => { cell.style.opacity = 0.08 + 0.92 * (bitmap?.[i] ?? 0) })
  answer.value = predict(drawing, model)
}
function point(event) {
  const { x, y } = new DOMPoint(event.clientX, event.clientY).matrixTransform(pad.getScreenCTM().inverse())
  return [x,y].map(value => Math.max(0, Math.min(100, Math.round(value*10)/10)))
}
pad.addEventListener('pointerdown', event => {
  if (pointer !== null || event.button !== 0) return
  pointer = event.pointerId
  pad.setPointerCapture(pointer)
  if (replaceSample) drawing = []
  replaceSample = false
  drawing.push([point(event)])
  answer.value = '–'
  cells.forEach(cell => { cell.style.opacity = 0.08 })
  paint()
})
pad.addEventListener('pointermove', event => {
  if (pointer !== event.pointerId) return
  const stroke = drawing.at(-1)
  const [x,y] = point(event)
  const [px,py] = stroke.at(-1)
  if (Math.hypot(x-px, y-py) < .6) return
  stroke.push([x,y])
  paint()
})
pad.addEventListener('lostpointercapture', event => {
  if (pointer !== event.pointerId) return
  pointer = null
  recognize()
})
function show(strokes) {
  if (pointer !== null) return
  drawing = strokes
  replaceSample = true
  paint()
  recognize()
}
document.querySelector('#clear').addEventListener('click', () => show([]))
document.querySelector('#example').addEventListener('click', () => {
  example = (example + 3) % 10
  show(samples[example])
})
show(drawing)

// The compact phone menu and full project list share the same selected demo.
const projects = [...document.querySelectorAll('.library button')]
const menu = document.querySelector('#project')
function selectProject(id) {
  for (const button of projects) {
    const target = button.getAttribute('aria-controls')
    const active = target === id
    document.getElementById(target).hidden = !active
    button.setAttribute('aria-pressed', String(active))
    if (active) {
      const file = button.dataset.file
      document.querySelector('#filename').textContent = file
      document.querySelector('#file-icon').src = 'assets/icons/' + (file.endsWith('.py') ? 'python' : 'jupyter') + '.svg'
      document.querySelector('#category').textContent = button.querySelector('span').textContent
      menu.value = id
    }
  }
}
projects.forEach(button => button.addEventListener('click', () => selectProject(button.getAttribute('aria-controls'))))
menu.addEventListener('change', () => selectProject(menu.value))
function range(id, draw) {
  const control = document.getElementById(id)
  function refresh() {
    document.querySelector('output[for="'+id+'"]').value = control.value
    draw(control.valueAsNumber)
  }
  control.addEventListener('input', refresh)
  refresh()
}

// Fit a linear output layer over a bank of fixed sine activations.
const series = Array.from({length: 201}, (_, i) => {
  const t = i/200 * Math.PI * 2
  return [1, 3, 7].map(n => Math.sin(t*n))
})
const trace = values => values.map((v,i) => (i ? 'L' : 'M') + 2*i + ' ' + (95 - 52*v)).join(' ')
const signal = series.map(([x,y,z]) => x + .45*y + .18*z)
document.querySelector('#target').setAttribute('d', trace(signal))
range('epochs', steps => {
  const weights = [0,0,0]
  const response = features => features.reduce((sum, v, j) => sum + v*weights[j], 0)
  for (let k=0;k<steps;k++) {
    const error = series.map((features,i) => response(features)-signal[i])
    weights.forEach((_,j) => {
      weights[j] -= .14 * series.reduce((sum,f,i) => sum + f[j]*error[i], 0) / series.length
    })
  }
  document.querySelector('#fit').setAttribute('d', trace(series.map(response)))
})

// K-means on illustrative purchase histories. No customer data leaves the page.
const centers = [[64,42],[106,136],[212,83],[304,143],[334,33]]
const points = Array.from({length:115}, (_,i) => {
  const [x,y] = centers[i%centers.length]
  return [x + 39*Math.cos(3.7*i), y + 23*Math.sin(1.4*i)]
})
const dots = points.map(([x,y]) => {
  const dot = document.createElementNS('http://www.w3.org/2000/svg','circle')
  dot.setAttribute('cx',x)
  dot.setAttribute('cy',y)
  dot.setAttribute('r',4)
  return document.querySelector('#clusters .plot').appendChild(dot)
})
range('groups', count => {
  let means = [0,3,2,1,4].slice(0,count).map(i => centers[i])
  const colors = ['#9fc7b8','#e3e2da','#e9ab7a','#75b9d3','#dcc468']
  for (let step=0;step<15;step++) {
    const sums = means.map(() => [0,0,0])
    points.forEach(([x,y],i) => {
      const d = means.map(([cx,cy]) => (cx-x)**2+(cy-y)**2)
      const label = d.indexOf(Math.min(...d))
      sums[label][0] += x
      sums[label][1] += y
      sums[label][2]++
      dots[i].setAttribute('fill', colors[label])
    })
    means = sums.map(([x,y,n],i) => n ? [x/n,y/n] : means[i])
  }
})
range('levels', levels => {
  const table = Array.from({length: levels}, (_,i) => i/(levels-1)).join(' ')
  document.querySelectorAll('#poster feComponentTransfer > *').forEach(channel => channel.setAttribute('tableValues',table))
})
const texts = [...document.querySelectorAll('#words input')]
function similarity() {
  const [a,b] = texts.map(text => new Set(text.value.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []))
  const total = new Set([...a,...b]).size
  const shared = [...a].filter(word => b.has(word)).length
  document.querySelector('#words output').value = total ? Math.round(100*shared/total)+'%' : '–'
}
texts.forEach(input => input.addEventListener('input', similarity))
similarity()
