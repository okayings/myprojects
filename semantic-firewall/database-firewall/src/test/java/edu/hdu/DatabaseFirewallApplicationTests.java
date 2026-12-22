package edu.hdu;

import au.com.bytecode.opencsv.CSVReader;
import com.alibaba.dashscope.aigc.generation.Generation;
import com.alibaba.dashscope.aigc.generation.GenerationParam;
import com.alibaba.dashscope.aigc.generation.GenerationResult;
import com.alibaba.dashscope.common.Message;
import com.alibaba.dashscope.common.Role;
import com.alibaba.dashscope.exception.InputRequiredException;
import com.alibaba.dashscope.exception.NoApiKeyException;
import com.alibaba.fastjson.JSON;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import edu.hdu.constants.InjectTypeConstants;
import edu.hdu.mapper.RuleMapper;
import edu.hdu.model.Rule;
import edu.hdu.model.SqlInjectionRule;
import edu.hdu.properties.GenerationProperties;
import edu.hdu.utils.SqlInjectionUtils;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;

import java.io.FileNotFoundException;
import java.io.FileReader;
import java.io.IOException;
import java.text.SimpleDateFormat;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import static edu.hdu.utils.SqlInjectionUtils.isValidSQL;

@SpringBootTest
class DatabaseFirewallApplicationTests {

    @Autowired
    private RuleMapper ruleMapper;

    @Autowired
    private GenerationProperties generationProperties;

    @Test
    public void testMatch(){
        String sql="hello world";
        System.out.println(sql.matches("(\\s*delay\\s*|\\s*sleep\\s*|\\s*waitfor\\s*)\\s*\\(.+\\).*"));
    }
    @Test
    public void test() throws Exception {
        CSVReader csvReader = new CSVReader(new FileReader("E:\\sqltest\\Modified_SQL_Dataset.csv"));
        List<String[]> sqlList = csvReader.readAll();
        List<String> escapedSqlList = new ArrayList<>();
        //获取规则表中的所有规则
        List<Rule> ruleList = ruleMapper.selectAll();

        int accurateCount = 0;
        int inaccurateCount = 0;
        int legalCount = 0;
        int illegalCount = 0;

        sqlList.remove(0);//去除第一行表头

        for (String[] strings : sqlList) {
            String sql = strings[0];
            int isInject =0;//标志是否为注入语句
            boolean isHit=false;//标志在规则表中是否命中
            int label = Integer.parseInt(strings[1]);
            //先和规则库中的规则匹配
            for (Rule rule : ruleList) {
                if (sql.matches(rule.getRule())){////规则表命中
                    isHit=true;
                    isInject=1;
                    System.out.println("规则命中，sql:"+sql+",rule:"+rule.getRule());
                    break;
                }
            }
            if (!isHit){//规则表未命中则通过机器模型校验
                isInject=SqlInjectionUtils.sqlInjectionCheck(sql);
            }

            if (isInject == 1) {
                illegalCount++;
            } else {
                legalCount++;
            }
            if (label == isInject) {
                accurateCount++;
            }
            if (label == 1 && isInject == 0) {
                inaccurateCount++;
                if (isValidSQL(sql)) {//校验是否是有效sql语句
                    escapedSqlList.add(sql);
                }
            }
        }
        csvReader.close();
        //数据统计
        int total = legalCount + illegalCount;
        System.out.println("===============数据统计===============");
        System.out.println("sql语句总数:" + total);
        System.out.println("合法的sql语句数量:" + legalCount);
        System.out.println("非法的sql语句数量:" + illegalCount);
        System.out.println("未判断出的注入语句数量:" + inaccurateCount);
        System.out.println("准确率:" + (double) accurateCount / total);
    }

    //未校验出的sql语句用ai生成正则插入数据库
//        for (String escapedSql : escapedSqlList) {
//            SqlInjectionRule sqlInjectionRule = aiCall(escapedSql);
//            if (sqlInjectionRule != null) {
//                boolean ret = insertRule(escapedSql, sqlInjectionRule);
//                if (ret) System.out.println(sqlInjectionRule.getRegex() + "---规则插入数据库成功");
//            }
//        }
    private boolean insertRule(String sql, SqlInjectionRule sqlInjectionRule) {
        try {
            Integer injectionType;
            String injectionTypeStr = sqlInjectionRule.getInjectionType();
            String regex = sqlInjectionRule.getRegex();
            Rule rule = new Rule();
            rule.setRule(regex);
            rule.setSqlText(sql);
            switch (injectionTypeStr) {
                case "Error-Based Injection" -> injectionType = InjectTypeConstants.ERROR_BASED_INJECTION;
                case "Blind Injection" -> injectionType = InjectTypeConstants.BLIND_INJECTION;
                case "Stacked Queries Injection" -> injectionType = InjectTypeConstants.STACKED_QUERIES_INJECTION;
                case "Time-Based Injection" -> injectionType = InjectTypeConstants.TIME_BASED_INJECTION;
                default -> injectionType = InjectTypeConstants.OTHER;
            }
            rule.setInjectType(injectionType);
            long timestamp = System.currentTimeMillis();
            rule.setTimestamp(timestamp);
            ruleMapper.insert(rule);
        } catch (Exception e) {
            e.printStackTrace();
            return false;
        }
        return true;
    }

    private SqlInjectionRule aiCall(String sql) throws NoApiKeyException, InputRequiredException {
        String s = """
                You are an SQL Injection Detection System. Your task is to analyze a given SQL statement, determine if it contains an SQL injection attack, and generate a corresponding regular expression to match similar SQL injection statements.
                 
                 Please follow these steps:
                 
                 1. Analyze the input SQL statement and identify if it contains any of the following types of SQL injection attacks:
                    - **Error-Based Injection**: Exploit improper error handling mechanisms to retrieve information from the database by triggering error messages through maliciously crafted SQL statements.
                    - **Blind Injection**: Infer database information by observing the system's behavior without receiving error messages, including Boolean-based and time-based blind injections.
                    - **Stacked Queries Injection**: Execute multiple queries in a single request, potentially leading to unauthorized database operations.
                    - **Time-Based Injection**: Use time delay functions in SQL queries to infer or deduce information from the database.
                 
                 2. Generate a corresponding regular expression for the identified SQL injection attack, ensuring:
                    - **Effectiveness**: The regex should correctly match SQL injection statements with similar structures.
                    - **Accuracy**: The regex should not incorrectly match legitimate SQL statements.
                 
                 **Input**:
                """
                + sql +
                """ 
                         **Output**:
                         Return the result in JSON format only, as follows:
                         
                         {
                             "injection_type": "{injection_type}",
                             "regex": "{regex}"
                         }
                                        
                        """;
        Generation gen = new Generation();


        Message systemMsg = Message.builder()
                .role(Role.SYSTEM.getValue())
                .content("You are a helpful assistant.")
                .build();

        Message userMsg = Message.builder()
                .role(Role.USER.getValue())
                .content(s)
                .build();
        GenerationParam param = GenerationParam.builder()
                .model(generationProperties.getModel())
                .messages(Arrays.asList(systemMsg, userMsg))
                .resultFormat(GenerationParam.ResultFormat.MESSAGE)
                .topP(generationProperties.getTopP())
                .apiKey(generationProperties.getApiKey())
                .build();

        GenerationResult result = gen.call(param);
        String content = result.getOutput().getChoices().get(0).getMessage().getContent();
        return JSON.parseObject(content, SqlInjectionRule.class);
    }

}
