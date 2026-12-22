package org.example;


import redis.clients.jedis.Jedis;

public class ConsumerTestA {

    @SuppressWarnings("resource")
    public static void main(String[] args) {
        Jedis jedis = new Jedis("127.0.0.1", 6379);
        MessageHandler handler = new MessageHandler();

        jedis.subscribe(handler, "channel1");

        //说明这个方法就是阻塞的方法，会一直阻塞在这里，所以应该单独开一个线程
        System.out.println(Thread.currentThread().getName());
    }
}