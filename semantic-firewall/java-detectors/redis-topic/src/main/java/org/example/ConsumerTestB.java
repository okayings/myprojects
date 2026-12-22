package org.example;

import redis.clients.jedis.Jedis;

/**
 * ClassName: bbb
 * Package: org.example
 * DESCRIPTION :
 *
 * @Author :WZY
 * @Create:2023/10/18 - 10:49
 * @Version: v1.0
 */
public class ConsumerTestB {

    @SuppressWarnings("resource")
    public static void main(String[] args) {
        Jedis jedis = new Jedis("127.0.0.1", 6379);
        MessageHandler handler = new MessageHandler();

        jedis.subscribe(handler, "channel1");

        System.out.println(Thread.currentThread().getName());
    }
}
