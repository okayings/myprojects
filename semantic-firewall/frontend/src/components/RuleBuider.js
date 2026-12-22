async function RuleBuilder (apikey, moudelName, input) {
  // 规则构建器逻辑
  const ret = await fetch('https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Authorization': apikey

    },
    body: JSON.stringify({
      'model': moudelName, // 替换为你的模型名称
      'input': {
        'messages': [
          {
            'role': 'system',
            'content': 'You are an SQL Injection Detection System. Your task is to analyze a given SQL statement, determine if it contains an SQL injection attack, and generate a corresponding regular expression to match similar SQL injection statements.返回的结果不要出现markdown格式。'
          },
          {
            'role': 'user',
            'content': input
          }
        ]
      }
    })
  }).then(response => response.json())
    .then(data => data.output.text)
    .catch(error => console.error('Error:', error))
  console.log(ret)
  return ret
}
const promot = `Please follow these steps:

1. Analyze the input SQL statement and identify if it contains any of the following types of SQL injection attacks:
   - **Error-Based Injection**: Exploit improper error handling mechanisms to retrieve information from the database by triggering error messages through maliciously crafted SQL statements.
   - **Blind Injection**: Infer database information by observing the system's behavior without receiving error messages, including Boolean-based and time-based blind injections.
   - **Stacked Queries Injection**: Execute multiple queries in a single request, potentially leading to unauthorized database operations.
   - **Time-Based Injection**: Use time delay functions in SQL queries to infer or deduce information from the database.

2. Generate a corresponding regular expression for the identified SQL injection attack, ensuring:
   - **Effectiveness**: The regex should correctly match SQL injection statements with similar structures.
   - **Accuracy**: The regex should not incorrectly match legitimate SQL statements.

**Input**: '\'\' and 1 =  (  if  (  (  load_file ( char ( 110,46,101,120,116  )  )  <>char ( 39,39  )  )  ,1,0  )  )  ;\''

**Output**:
Return the result in JSON format only, as follows:


{
    "injection_type": "{injection_type}",
    "regex": "{regex}"
}


 `
RuleBuilder('', 'qwen-max-0428', promot)
