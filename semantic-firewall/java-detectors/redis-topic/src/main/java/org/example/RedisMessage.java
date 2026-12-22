package org.example;

import java.security.PublicKey;

/**
 * ClassName: Man
 * Package: org.example
 * DESCRIPTION :
 *
 * @Author :WZY
 * @Create:2023/10/18 - 11:21
 * @Version: v1.0
 */
public class RedisMessage extends DroolsRule{
    // "add" , "update" , "delete"
    private String type ;

    private String ruleName ;

    public String getType() {
        return type;
    }

    public void setType(String type) {
        this.type = type;
    }

    public String getRuleName() {
        return ruleName;
    }

    public void setRuleName(String ruleName) {
        this.ruleName = ruleName;
    }

    public RedisMessage() {
        super();

    }
}
