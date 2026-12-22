export default {
  timestampToDate (timestamp) {
    // 时间戳是毫秒为单位，如果给定的是秒为单位的时间戳，需要乘以1000
    var date = new Date(timestamp)

    // 获取年、月、日、时、分、秒
    var year = date.getFullYear()
    var month = ('0' + (date.getMonth() + 1)).slice(-2) // getMonth()返回的月份是从0开始的，所以需要+1
    var day = ('0' + date.getDate()).slice(-2)
    var hours = ('0' + date.getHours()).slice(-2)
    var minutes = ('0' + date.getMinutes()).slice(-2)
    var seconds = ('0' + date.getSeconds()).slice(-2)

    // 格式化日期时间字符串
    var formattedDate = year + '-' + month + '-' + day + ' ' + hours + ':' + minutes + ':' + seconds

    return formattedDate
  }

}
