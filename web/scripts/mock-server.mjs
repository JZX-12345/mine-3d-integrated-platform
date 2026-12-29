import http from 'node:http'

const PORT = Number(process.env.MOCK_PORT || 8765)
const DELAY = Number(process.env.MOCK_DELAY_MS || 260)

const scene = {
  demo: true,
  epoch: '2026-12-01',
  portal: [0, 0, 0],
  routes: [
    {
      id: 'R1',
      name: '主巷',
      points: [
        [0, 0, 0],
        [0, 6, -0.425],
        [0, 12, -0.844],
        [0.627, 17.967, -1.253],
        [2.481, 23.673, -1.646],
        [5.481, 28.869, -2.02],
        [9.175, 33.597, -2.371],
        [12.355, 38.685, -2.697],
        [14.407, 44.323, -2.997],
        [15.034, 50.29, -3.271],
        [14.199, 56.232, -3.52],
        [12.147, 61.87, -3.746],
        [9.517, 67.263, -3.953],
        [6.887, 72.656, -4.144],
        [5.233, 78.424, -4.325],
        [5.233, 84.424, -4.5],
      ],
    },
    {
      id: 'R2',
      name: '支巷',
      points: [
        [14.407, 44.323, -2.997],
        [18.32, 45.155, -3.197],
        [22.32, 45.155, -3.386],
        [26.281, 44.598, -3.557],
        [30.145, 43.563, -3.706],
        [34.123, 43.145, -3.837],
        [37.927, 44.381, -3.957],
      ],
    },
  ],
  sections: [
    { id: 'S01', route: 'R1', s: 10, width: 4.2, height: 3.6, pos: [0, 10, -0.704] },
    { id: 'S02', route: 'R1', s: 22, width: 3.8, height: 3.4, pos: [1.863, 21.771, -1.515] },
    { id: 'S03', route: 'R1', s: 35, width: 3.5, height: 3.1, pos: [8.56, 32.81, -2.313] },
    { id: 'S04', route: 'R1', s: 48, width: 4, height: 2.8, pos: [14.407, 44.324, -2.997] },
    { id: 'S05', route: 'R1', s: 62, width: 3.2, height: 3, pos: [13.515, 58.112, -3.595] },
    { id: 'S06', route: 'R1', s: 77, width: 3.9, height: 3.3, pos: [7.325, 71.758, -4.112] },
    { id: 'S07', route: 'R1', s: 88, width: 4.4, height: 3.2, pos: [5.233, 82.424, -4.442] },
    { id: 'S08', route: 'R2', s: 5, width: 3.6, height: 3.2, pos: [19.32, 45.155, -3.244] },
    { id: 'S09', route: 'R2', s: 11, width: 3, height: 3.4, pos: [25.29, 44.737, -3.514] },
    { id: 'S10', route: 'R2', s: 17, width: 3.4, height: 2.6, pos: [31.139, 43.459, -3.739] },
    { id: 'S11', route: 'R2', s: 22, width: 3.8, height: 3, pos: [36.025, 43.763, -3.897] },
  ],
  temps: [
    { id: 'T01', name: '拱顶', temp: 33, abnormal: true, pos: [-1.2, 1.4, 3.35] },
    { id: 'T02', name: '左拱肩', temp: 28.4, abnormal: false, pos: [-2.1, 0.9, 2.65] },
    { id: 'T03', name: '右拱肩', temp: 30.6, abnormal: true, pos: [2, 1.1, 2.65] },
    { id: 'T04', name: '拱顶北侧', temp: 36.8, abnormal: true, pos: [0.4, 3.2, 3.45] },
    { id: 'T05', name: '左墙脚', temp: 26.2, abnormal: false, pos: [-2.35, 1, 0.55] },
    { id: 'T06', name: '右墙脚外地坪', temp: 24.9, abnormal: false, pos: [2.8, 2.2, 0.08] },
    { id: 'T07', name: '右墙脚', temp: 31.3, abnormal: true, pos: [2.35, 2.8, 0.7] },
  ],
}

function routeById(id) {
  return scene.routes.find((item) => item.id === id) ?? scene.routes[0]
}

function horizontalLength(route) {
  let total = 0
  for (let index = 1; index < route.points.length; index += 1) {
    const previous = route.points[index - 1]
    const current = route.points[index]
    total += Math.hypot(current[0] - previous[0], current[1] - previous[1])
  }
  return total
}

function routeSections(routeId) {
  return scene.sections.filter((section) => section.route === routeId)
}

function format(value, digits = 2) {
  return Number(value).toFixed(digits)
}

function detectQuestion(body) {
  if (body.question) return body.question
  const text = body.text ?? ''
  if (/最窄|净宽最小|最小净宽/.test(text)) return 'Q04'
  if (/净高最小|最小净高|最矮|最低断面/.test(text)) return 'Q05'
  if (/多宽|多高|断面.*尺寸|尺寸.*断面/.test(text)) return 'Q06'
  if (/最高温|温度最高|最热/.test(text)) return 'Q07'
  if (/热异常|异常点/.test(text) && /几个|多少|数量|计数|统计/.test(text)) return 'Q08'
  if (/高差|高程差|落差/.test(text)) return 'Q03'
  if (/多长|长度|全长/.test(text)) return 'Q02'
  if (/井口|入口|拱门/.test(text)) return 'Q01'
  return null
}

function queryAnswer(body) {
  const route = routeById(body.route)
  const text = String(body.text ?? '')
  const target = body.target ? String(body.target).toUpperCase() : null

  if (/触发错误|模拟失败/.test(text)) {
    return { status: 503, payload: { detail: '模拟服务暂时不可用，请稍后重试。' } }
  }

  if (/报告|简报/.test(text)) {
    const withMap = !/简报/.test(text)
    const section = scene.sections.find((item) => item.id === target)
    const files = withMap
      ? [
          { name: `主巷净空分析图文报告_${scene.epoch}.docx`, url: '/api/files/mock/report.docx' },
          { name: `主巷净空分析图文报告_${scene.epoch}.pdf`, url: '/api/files/mock/report.pdf' },
        ]
      : [{ name: `主巷净空简报_${scene.epoch}.docx`, url: '/api/files/mock/brief.docx' }]
    return {
      status: 200,
      payload: {
        answer: withMap
          ? `已整理${route.name}（${route.id}）已测断面的净空情况，并配以位置图。报告包含观测日期、分析范围、实测结果、主要发现与数据来源。${section ? `本次重点断面为 ${section.id}。` : ''}\n\n已生成图文报告，请通过下方链接下载文件。`
          : `已根据当前查询结果整理文字简报，概述${route.name}（${route.id}）的断面净空与测点情况。不新增专题图。\n\n已生成报告，请通过下方链接下载文件。`,
        targets: ['R1', 'S05', 'T04'],
        files,
        mode: withMap ? '规则图文报告' : '规则报告',
      },
    }
  }

  const kind = /M01|井上下综合平面图/.test(text)
    ? 'M01'
    : /M02|巷道断面位置图/.test(text)
      ? 'M02'
      : /M03|地表热异常分布图/.test(text)
        ? 'M03'
        : null
  if (kind) {
    const fileNames = {
      M01: `M01_井上下综合平面图_${scene.epoch}.pdf`,
      M02: `M02_巷道断面位置图_${route.id}.pdf`,
      M03: `M03_地表热异常分布图_${scene.epoch}.pdf`,
    }
    const targets =
      kind === 'M01'
        ? [route.id, ...routeSections(route.id).map((item) => item.id), 'T04']
        : kind === 'M02'
          ? [target && target.startsWith('S') ? target : routeSections(route.id)[0].id]
          : ['T04', 'T01', 'T03', 'T07']
    return {
      status: 200,
      payload: {
        answer:
          kind === 'M01'
            ? `已按 M01 井上下综合平面图模板，为${route.name}（${route.id}）生成本期专题图。`
            : kind === 'M02'
              ? `已按 M02 巷道断面位置图模板，生成${route.name}（${route.id}）的断面位置图。`
              : '已按 M03 地表热异常分布图模板，生成本期热异常分布图。',
        targets,
        files: [{ name: fileNames[kind], url: `/api/files/mock/${kind.toLowerCase()}.pdf` }],
        mode: '规则制图',
      },
    }
  }

  const question = detectQuestion(body)
  if (question === 'Q01') {
    return {
      status: 200,
      payload: {
        answer: '井口位于地面拱门处，局部坐标为（东 0.00 米、北 0.00 米、高 0.00 米）。从井口沿北向进入主巷。',
        targets: ['portal'],
        files: [],
        mode: '规则问答',
      },
    }
  }
  if (question === 'Q02') {
    return {
      status: 200,
      payload: {
        answer: `${route.name}（${route.id}）已测水平长度为 ${format(horizontalLength(route))} 米（按巷道中线各相邻点的水平投影累计）。`,
        targets: [route.id],
        files: [],
        mode: '规则问答',
      },
    }
  }
  if (question === 'Q03') {
    const startZ = route.points[0][2]
    const endZ = route.points[route.points.length - 1][2]
    const delta = endZ - startZ
    return {
      status: 200,
      payload: {
        answer: `${route.name}（${route.id}）终点高程减起点高程为 ${format(delta)} 米；起点高程 ${format(startZ)} 米，终点高程 ${format(endZ)} 米，路线整体${delta < 0 ? '下降' : delta > 0 ? '上升' : '持平'}。`,
        targets: [route.id],
        files: [],
        mode: '规则问答',
      },
    }
  }
  if (question === 'Q04' || question === 'Q05') {
    const field = question === 'Q04' ? 'width' : 'height'
    const label = question === 'Q04' ? '净宽' : '净高'
    const sections = routeSections(route.id)
    const value = Math.min(...sections.map((item) => item[field]))
    const tied = sections.filter((item) => Math.abs(item[field] - value) < 1e-9)
    return {
      status: 200,
      payload: {
        answer: `${route.name}（${route.id}）已测断面中，最小${label}为 ${format(value)} 米，共 ${tied.length} 个并列断面：${tied.map((item) => `${item.id}（里程 ${format(item.s)} 米）`).join('、')}。`,
        targets: tied.map((item) => item.id),
        files: [],
        mode: '规则问答',
      },
    }
  }
  if (question === 'Q06') {
    const section = scene.sections.find((item) => item.id === target)
    if (!section) {
      return {
        status: 200,
        payload: {
          answer: '请先选择或指定一个断面编号（例如 S01），我再查询它的净宽和净高。',
          targets: [],
          files: [],
          mode: '待补充对象',
        },
      }
    }
    return {
      status: 200,
      payload: {
        answer: `${section.id} 断面位于${route.name}（${route.id}）里程 ${format(section.s)} 米处，净宽 ${format(section.width)} 米，净高 ${format(section.height)} 米。`,
        targets: [section.id],
        files: [],
        mode: '规则问答',
      },
    }
  }
  if (question === 'Q07') {
    const highest = Math.max(...scene.temps.map((item) => item.temp))
    const tied = scene.temps.filter((item) => item.temp === highest)
    return {
      status: 200,
      payload: {
        answer: `拱门周边测温点中最高温度为 ${format(highest, 1)} ℃，共 ${tied.length} 个并列测点：${tied.map((item) => `${item.id}（${item.name}，东 ${format(item.pos[0])} 米、北 ${format(item.pos[1])} 米、高 ${format(item.pos[2])} 米）`).join('、')}。`,
        targets: tied.map((item) => item.id),
        files: [],
        mode: '规则问答',
      },
    }
  }
  if (question === 'Q08') {
    const abnormal = scene.temps.filter((item) => item.abnormal)
    return {
      status: 200,
      payload: {
        answer: `拱门周边共有 ${abnormal.length} 个热异常点（按点号去重统计）：${abnormal.map((item) => item.id).join('、')}。`,
        targets: abnormal.map((item) => item.id),
        files: [],
        mode: '规则问答',
      },
    }
  }

  return {
    status: 200,
    payload: {
      answer: '暂未识别您的查询意图。当前支持井口位置、巷道水平长度、起终点高差、最窄或净高最小的断面、断面净宽净高、最高温测点和热异常点数量等查询，也支持明确要求生成位置图、专题图或报告。请换一种说法，或直接选择 Q01 至 Q08。',
      targets: target ? [target] : [],
      files: [],
      mode: '未匹配',
    },
  }
}

function sendJson(response, status, payload) {
  response.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
  })
  response.end(JSON.stringify(payload))
}

function readBody(request) {
  return new Promise((resolve, reject) => {
    let body = ''
    request.setEncoding('utf8')
    request.on('data', (chunk) => {
      body += chunk
      if (body.length > 200000) reject(new Error('请求正文过大'))
    })
    request.on('end', () => resolve(body))
    request.on('error', reject)
  })
}

const server = http.createServer(async (request, response) => {
  const url = new URL(request.url ?? '/', 'http://127.0.0.1')
  if (request.method === 'GET' && url.pathname === '/api/scene') {
    await new Promise((resolve) => setTimeout(resolve, DELAY))
    sendJson(response, 200, scene)
    return
  }
  if (request.method === 'POST' && url.pathname === '/api/query') {
    try {
      const body = JSON.parse(await readBody(request))
      await new Promise((resolve) => setTimeout(resolve, DELAY))
      const result = queryAnswer(body)
      sendJson(response, result.status, result.payload)
    } catch {
      sendJson(response, 400, { detail: '请求正文格式不正确。' })
    }
    return
  }
  if (request.method === 'GET' && url.pathname.startsWith('/api/files/mock/')) {
    response.writeHead(200, {
      'Content-Type': 'text/plain; charset=utf-8',
      'Content-Disposition': 'inline; filename="mock-result.txt"',
      'Cache-Control': 'no-store',
    })
    response.end('模拟成果文件：仅用于前端联调与界面测试。')
    return
  }
  sendJson(response, 404, { detail: '未找到请求的模拟接口。' })
})

server.listen(PORT, '127.0.0.1', () => {
  process.stdout.write(`模拟数据服务已启动：http://127.0.0.1:${PORT}\n`)
})
