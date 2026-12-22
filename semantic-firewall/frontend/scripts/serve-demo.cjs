const express = require('express')
const path = require('path')
const fs = require('fs')
const installDemoApi = require('../mock/firewall-demo')

const app = express()
const directory = path.resolve(__dirname, '..', 'dist-demo')
const port = Number(process.env.DEMO_PORT || 17823)

if (!fs.existsSync(path.join(directory, 'index.html'))) {
  console.error('Please run npm run build:demo first.')
  process.exit(1)
}

installDemoApi(app)
app.use(express.static(directory))
app.get('/', (req, res) => res.sendFile(path.join(directory, 'index.html')))

app.listen(port, '127.0.0.1', () => {
  console.log('Semantic Firewall demo: http://127.0.0.1:' + port + '/')
})
