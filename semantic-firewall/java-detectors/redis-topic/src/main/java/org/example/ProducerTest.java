package org.example;


import java.util.Date;

import com.alibaba.fastjson.JSONObject;
import redis.clients.jedis.Jedis;

public class ProducerTest {

    @SuppressWarnings("resource")
    public static void main(String[] args) {
        Jedis jedis = new Jedis("127.0.0.1", 6379);
        // 向“channel1”的频道发送消息, 返回订阅者的数量
//        Long publishCount = jedis.publish("channel1", new Date() + ": hello redis channel1");
//        jedis.publish("channel1","第二条消息") ;
//        System.out.println(Thread.currentThread().getName());

        //  jedis.publish("channel1", "close channel");
      //  System.out.println("发送成功，该频道有" + publishCount + "个订阅者");







        DroolsRule droolsRule = new DroolsRule() ;
        String rule2 = "package first \n" +
                "\n" +
                "rule \"Prevent SQL Injection9\" \n" +
                "salience 1"+
                "when \n" +
                "    $s : String( this matches \".*[;\\\\-\\\\'].*\" ) \n" +
                "then \n" +
                "    System.out.println(\"SQL\" + \"Injection\"+\"Warnings!!!这是redis更新的规则\\n\"); \n" +
                "drools.halt();\n" +
                "end";
        droolsRule.setRuleContent(rule2);
        droolsRule.setRuleId(199L);
        droolsRule.setKieBaseName("6");
        droolsRule.setKiePackageName("first");
        droolsRule.setType("add");
        droolsRule.setRuleName("Prevent SQL Injection9");





        JSONObject droolsRuleObject = (JSONObject) JSONObject.toJSON(droolsRule);
        String jsonString = droolsRuleObject.toJSONString();
        jedis.publish("channel1" , jsonString) ;

    }
}