package edu.hdu.plugin.interceptor;

import com.alibaba.dashscope.aigc.generation.Generation;
import com.alibaba.dashscope.aigc.generation.GenerationParam;
import com.alibaba.dashscope.aigc.generation.GenerationResult;
import com.alibaba.dashscope.common.Message;
import com.alibaba.dashscope.common.Role;
import com.alibaba.dashscope.exception.InputRequiredException;
import com.alibaba.dashscope.exception.NoApiKeyException;
import com.alibaba.fastjson.JSON;
import edu.hdu.plugin.constants.InjectTypeConstants;
import edu.hdu.plugin.mapper.RuleMapper;
import edu.hdu.plugin.model.Rule;
import edu.hdu.plugin.model.SqlInjectionRule;
import edu.hdu.plugin.properties.GenerationProperties;
import lombok.extern.slf4j.Slf4j;
import org.apache.ibatis.executor.Executor;
import org.apache.ibatis.mapping.BoundSql;
import org.apache.ibatis.mapping.MappedStatement;
import org.apache.ibatis.mapping.ParameterMapping;
import org.apache.ibatis.plugin.Interceptor;
import org.apache.ibatis.plugin.Intercepts;
import org.apache.ibatis.plugin.Invocation;
import org.apache.ibatis.plugin.Signature;
import org.apache.ibatis.reflection.MetaObject;
import org.apache.ibatis.session.Configuration;
import org.apache.ibatis.session.ResultHandler;
import org.apache.ibatis.session.RowBounds;
import org.apache.ibatis.type.TypeHandlerRegistry;
import org.jetbrains.annotations.NotNull;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;
import org.springframework.util.CollectionUtils;

import java.text.DateFormat;
import java.text.SimpleDateFormat;
import java.util.*;

import static edu.hdu.plugin.utils.SqlInjectionUtils.sqlInjectionCheck;


@Intercepts({
        @Signature(type = Executor.class, method = "query", args = {MappedStatement.class, Object.class, RowBounds.class, ResultHandler.class}),
        @Signature(type = Executor.class, method = "update", args = {MappedStatement.class, Object.class})
})
@Slf4j
@Component
public class SqlInterceptor implements Interceptor {

    @Autowired
    private RuleMapper ruleMapper;

    @Autowired
    private GenerationProperties generationProperties;

    @Override
    public Object intercept(Invocation invocation) throws Throwable {
        String sql = getSql(invocation);
        List<Rule> ruleList = ruleMapper.selectAll();
        //先匹配规则库中的规则
        if (!CollectionUtils.isEmpty(ruleList)){
            for (Rule rule : ruleList) {
                //规则命中
                if (sql.matches(rule.getRule())){
                    log.error("存在sql注入风险,sql语句:{}",sql);
                    throw new RuntimeException("存在sql注入风险!");
                }
            }
        }
        if (sqlInjectionCheck(sql)==1) {
            //ai生成规则
            SqlInjectionRule sqlInjectionRule = aiCall(sql);
            boolean ret = insertRule(sql, sqlInjectionRule);
            if (!ret){
                log.debug("添加规则失败");
            }
            log.error("存在sql注入风险,sql语句:{}",sql);
            throw new RuntimeException("存在sql注入风险!");
        }
        return invocation.proceed();
    }

    @NotNull
    private static String getSql(Invocation invocation) {
        // 获取sql语句
        MappedStatement mappedStatement = (MappedStatement) invocation.getArgs()[0];
        Object parameter = null;
        if (invocation.getArgs().length > 1) {
            parameter = invocation.getArgs()[1];
        }
        BoundSql boundSql = mappedStatement.getBoundSql(parameter);
        Configuration configuration = mappedStatement.getConfiguration();
        Object parameterObject = boundSql.getParameterObject();
        List<ParameterMapping> parameterMappings = boundSql.getParameterMappings();
        String sql = boundSql.getSql().replaceAll("[\\s]+", " ").toLowerCase();
        if (parameterMappings.size() > 0 && parameterObject != null) {
            TypeHandlerRegistry typeHandlerRegistry = configuration.getTypeHandlerRegistry();
            if (typeHandlerRegistry.hasTypeHandler(parameterObject.getClass())) {
                sql = sql.replaceFirst("\\?", formatParameterValue(parameterObject));
            } else {
                MetaObject metaObject = configuration.newMetaObject(parameterObject);
                for (ParameterMapping parameterMapping : parameterMappings) {
                    String propertyName = parameterMapping.getProperty();
                    Object obj;
                    if (metaObject.hasGetter(propertyName)) {
                        obj = metaObject.getValue(propertyName);
                        sql = sql.replaceFirst("\\?", formatParameterValue(obj));
                    } else if (boundSql.hasAdditionalParameter(propertyName)) {
                        obj = boundSql.getAdditionalParameter(propertyName);
                        sql = sql.replaceFirst("\\?", formatParameterValue(obj));
                    }
                }
            }
        }
        return sql;
    }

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

    private static String formatParameterValue(Object obj) {
        if (obj == null) {
            return "NULL";
        } else {
            String value = obj.toString();
            if (obj instanceof Date) {
                DateFormat dateFormat = new SimpleDateFormat("yyyy-MM-dd");
                value = dateFormat.format((Date) obj);
            }
            if (!(obj instanceof Number) && !(obj instanceof Boolean)) {
                value = "'" + value + "'";
            }
            return value;
        }
    }


    @Override
    public Object plugin(Object target) {
        return Interceptor.super.plugin(target);
    }

    @Override
    public void setProperties(Properties properties) {
        Interceptor.super.setProperties(properties);
    }
}
