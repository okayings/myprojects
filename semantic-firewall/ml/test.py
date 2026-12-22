import sqlparse
import pandas as pd
from datetime import datetime
# 读取数据集


def test():
    data = pd.read_csv('./datasets/MMMModified_SQL_Dataset.csv',
                       encoding='utf-8-sig')
    # 将数据集按行切分
    data_list = data.values.tolist()
    # 打印数据集中数据条数
    print(f"共计语句：", len(data_list), "条")
    start_time = datetime.now()
    print(f"开始时间：", start_time.strftime('%Y-%m-%d %H:%M:%S'))
    # 开始解析数据集
    for i in range(len(data_list)):
        # 解析SQL语句
        sql = data_list[i][0]
        try:
            parsed_sql = sqlparse.parse(sql)[0]
            # 打印解析后的SQL语句
            print(f"第{i+1}条语句：", parsed_sql.tokens, "\n")
        except:
            print(f"第{i+1}条语句解析失败！")
    now_time = datetime.now()
    print(f"结束时间：", now_time.strftime('%Y-%m-%d %H:%M:%S'))
    print(f"共计耗时：", (now_time - start_time).seconds, "秒")
    # 平均耗时
    print(f"平均耗时：", (now_time - start_time).seconds/len(data_list)*1000, "ms/条")


sql = """
SELECT column1, column2
FROM table_name
WHERE condition1 = 'value' AND condition2 > 5;
"""
print(sqlparse.parse(sql)[0].tokens)
