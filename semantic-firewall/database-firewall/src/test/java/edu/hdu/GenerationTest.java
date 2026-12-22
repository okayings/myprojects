package edu.hdu;

import com.alibaba.dashscope.aigc.generation.Generation;
import com.alibaba.dashscope.aigc.generation.GenerationParam;
import com.alibaba.dashscope.aigc.generation.GenerationResult;
import com.alibaba.dashscope.common.Message;
import com.alibaba.dashscope.common.Role;
import com.alibaba.dashscope.exception.InputRequiredException;
import com.alibaba.dashscope.exception.NoApiKeyException;
import com.alibaba.fastjson.JSON;
import edu.hdu.model.SqlInjectionRule;
import edu.hdu.properties.GenerationProperties;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.stereotype.Component;

import java.util.Arrays;

@SpringBootTest
public class GenerationTest {

    @Autowired
    private GenerationProperties generationProperties;

    @Test
    public void testAiCall() throws NoApiKeyException, InputRequiredException {
        String sql="group by users.id users.username users.password users.privs having 1=1--";
        String s= """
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
                +sql+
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
        SqlInjectionRule sqlInjectionRule = JSON.parseObject(content, SqlInjectionRule.class);
        System.out.println(sqlInjectionRule);
    }

}
