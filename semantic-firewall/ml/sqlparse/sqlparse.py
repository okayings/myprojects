import re
from typing import List, Dict


def parse_sql(sql_query: str) -> Dict[str, List[List[str]]]:
    """
    解析 SQL 查询语句并返回解析结果

    Args:
        sql_query (str): 需要解析的 SQL 查询语句

    Returns:
        dict: 解析结果,包含以下键值对:
            - 'statements': 查询语句中的所有子语句,每个子语句是一个词素(token)列表
            - 'keywords': 查询语句中的所有关键字,每个关键字是一个词素(token)列表
            - 'identifiers': 查询语句中的所有标识符,每个标识符是一个词素(token)列表
            - 'literals': 查询语句中的所有字面量,每个字面量是一个词素(token)列表
            - 'functions': 查询语句中的所有函数,每个函数是一个词素(token)列表
            - 'subqueries': 查询语句中的所有子查询,每个子查询是一个词素(token)列表
            - 'joins': 查询语句中的所有连接,每个连接是一个词素(token)列表
            - 'windows': 查询语句中的所有窗口函数,每个窗口函数是一个词素(token)列表
    """
    # 定义 SQL 语法的正则表达式
    keyword_pattern = r'\b(SELECT|FROM|WHERE|ORDER\s+BY|GROUP\s+BY|HAVING|LIMIT|UPDATE|SET|DELETE|INSERT\s+INTO|VALUES|AS|AND|OR|NOT|IN|LIKE|IS|NULL|BETWEEN|EXISTS|ANY|ALL|SOME|UNION|INTERSECT|EXCEPT|JOIN|ON|USING|LEFT|RIGHT|INNER|OUTER|CROSS|DISTINCT)\b'
    identifier_pattern = r'[a-zA-Z_][a-zA-Z0-9_]*'
    literal_pattern = r"('[^']*'|[0-9]+(?:\.[0-9]+)?)"
    function_pattern = r'[a-zA-Z_][a-zA-Z0-9_]*\s*\('
    subquery_pattern = r'\(.*?\)'
    join_pattern = r'\b(JOIN|LEFT\s+JOIN|RIGHT\s+JOIN|INNER\s+JOIN|OUTER\s+JOIN|CROSS\s+JOIN)\b'
    window_pattern = r'\b(OVER|PARTITION\s+BY|ORDER\s+BY|ROWS\s+BETWEEN|RANGE\s+BETWEEN)\b'

    # 初始化结果字典
    parsed_result = {
        'statements': [],
        'keywords': [],
        'identifiers': [],
        'literals': [],
        'functions': [],
        'subqueries': [],
        'joins': [],
        'windows': []
    }

    # 分割查询语句
    statements = re.split(r';\s*', sql_query.strip())

    for statement in statements:
        if statement:
            # 对每个子语句进行标记(token)化
            tokens = []
            current_token = ''
            in_literal = False
            in_function = False
            in_subquery = 0
            in_join = False
            in_window = False
            for char in statement:
                if char.isspace() and not in_literal and not in_function and in_subquery == 0 and not in_join and not in_window:
                    if current_token:
                        tokens.append(current_token)
                        current_token = ''
                elif char == "'" and not in_literal and not in_function and in_subquery == 0 and not in_join and not in_window:
                    in_literal = True
                    if current_token:
                        tokens.append(current_token)
                        current_token = "'"
                elif char == "'" and in_literal:
                    in_literal = False
                    current_token += "'"
                elif char == "(" and not in_literal and not in_function and in_subquery == 0 and not in_join and not in_window:
                    in_function = True
                    if current_token:
                        tokens.append(current_token)
                        current_token = "("
                elif char == ")" and in_function:
                    in_function = False
                    current_token += ")"
                    tokens.append(current_token)
                    current_token = ''
                elif char == "(" and not in_literal and not in_function and in_subquery == 0 and not in_join and not in_window:
                    in_subquery += 1
                    if current_token:
                        tokens.append(current_token)
                        current_token = "("
                elif char == ")" and in_subquery > 0:
                    in_subquery -= 1
                    current_token += ")"
                    if in_subquery == 0:
                        tokens.append(current_token)
                        current_token = ''
                elif re.match(join_pattern, current_token + char, re.IGNORECASE):
                    in_join = True
                    if current_token:
                        tokens.append(current_token)
                    current_token = char
                elif in_join and char.isspace():
                    in_join = False
                    tokens.append(current_token)
                    current_token = ''
                elif re.match(window_pattern, current_token + char, re.IGNORECASE):
                    in_window = True
                    if current_token:
                        tokens.append(current_token)
                    current_token = char
                elif in_window and char.isspace():
                    in_window = False
                    tokens.append(current_token)
                    current_token = ''
                else:
                    current_token += char

            if current_token:
                tokens.append(current_token)

            parsed_result['statements'].append(tokens)

            # 识别关键字、标识符、字面量、函数、子查询、连接和窗口函数
            for token in tokens:
                if re.match(keyword_pattern, token, re.IGNORECASE):
                    parsed_result['keywords'].append([token])
                elif re.match(identifier_pattern, token):
                    parsed_result['identifiers'].append([token])
                elif re.match(literal_pattern, token):
                    parsed_result['literals'].append([token])
                elif re.match(function_pattern, token):
                    parsed_result['functions'].append([token])
                elif re.match(subquery_pattern, token):
                    parsed_result['subqueries'].append([token])
                elif re.match(join_pattern, token, re.IGNORECASE):
                    parsed_result['joins'].append([token])
                elif re.match(window_pattern, token, re.IGNORECASE):
                    parsed_result['windows'].append([token])

    return parsed_result


# 示例用法
sql_query = """
    SELECT users.id, users.name, orders.order_date, SUM(orders.total_amount) OVER (PARTITION BY users.id ORDER BY orders.order_date ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running_total
    FROM users
    JOIN orders ON users.id = orders.user_id
    WHERE users.email LIKE '%@example.com'
    ORDER BY orders.order_date DESC
    LIMIT 10;
    UPDATE users
    SET email = 'new@example.com'
    WHERE id = 1;
"""

parsed_result = parse_sql(sql_query)
print("Statements:", parsed_result)
