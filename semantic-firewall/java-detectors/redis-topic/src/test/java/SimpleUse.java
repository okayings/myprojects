import redis.clients.jedis.Jedis;

import java.io.Serializable;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.util.Random;

public class SqlInjectionDetector {

    private static final Jedis jedis = new Jedis("localhost", 6379); // 根据你的Redis配置调整
    private static final Random random = new Random();

    public static String hashSql(String sql) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest(sql.getBytes());
            StringBuilder hexString = new StringBuilder();
            for (byte b : bytes) {
                hexString.append(String.format("%02x", b));
            }
            return hexString.toString();
        } catch (Exception e) {
            throw new RuntimeException("Hashing failed", e);
        }
    }

    public static String checkCacheAndGetResult(String sql) {
        String sqlHash = hashSql(sql);
        String result = jedis.get(sqlHash);
        if (result != null) {
            System.out.println("从缓存中获取结果: " + result);
            return result;
        }
        return null; // 未找到缓存结果
    }

    public static void cacheResult(String sql, String result, boolean useRandomExpire) {
        String sqlHash = hashSql(sql);
        int expireSeconds = useRandomExpire ? random.nextInt(300) + 300 : 600; // 随机或固定过期时间
        jedis.setex(sqlHash, result, expireSeconds);
        System.out.println("缓存结果，过期时间：" + expireSeconds + "秒");
    }

    public static String detectSqlInjection(String sql) {
        // 示例检测逻辑，真实情况下应该更复杂
        return "safe".equals(sql.toLowerCase().contains("drop") || sql.toLowerCase().contains("delete") ? "malicious" : "safe";
    }

    public static void main(String[] args) {
        String sqlQuery = "SELECT * FROM users WHERE id = 1";
        String cachedResult = checkCacheAndGetResult(sqlQuery);
        if (cachedResult == null) {
            String detectionResult = detectSqlInjection(sqlQuery);
            System.out.println("检测结果: " + detectionResult);
            cacheResult(sqlQuery, detectionResult, true);
        }
    }
}
}
