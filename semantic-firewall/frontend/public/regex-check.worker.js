self.onmessage = function(event) {
  try {
    const expression = new RegExp(event.data.rule, 'i')
    self.postMessage({ matched: expression.test(event.data.sql) })
  } catch (error) {
    self.postMessage({ error: error.message })
  }
}
