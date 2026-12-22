import org.apache.commons.codec.binary.Base64;
import org.junit.jupiter.api.Test;

import javax.crypto.Cipher;
import javax.crypto.spec.SecretKeySpec;

/**
 * ClassName: TestDES
 * Package: PACKAGE_NAME
 * DESCRIPTION :
 *
 * @Author :WZY
 * @Create:2023/9/21 - 13:41
 * @Version: v1.0
 */
public class TestDES {
    @Test
    public void testDES() throws Exception {
        // 明文
        String plainText = "我喜欢上《网络空间安全\n" +
                "理论与技术（乙）》课，我愿意接受这1次challenge\n" +
                "！";
        System.out.println("明文：" + plainText);

        String originKey = "12345678";

        SecretKeySpec key = new SecretKeySpec(originKey.getBytes(), "DES");

        //获取单例类
        Cipher cipher = Cipher.getInstance("DES");

        cipher.init(Cipher.ENCRYPT_MODE, key);
        // 3.用加密工具类对象对明文进行加密
        byte[] encipherByte = cipher.doFinal(plainText.getBytes());
        // 防止乱码，使用Base64编码
        String encode = Base64.encodeBase64String(encipherByte);
        System.out.println("加密：" + encode);

        cipher.init(Cipher.DECRYPT_MODE, key);
        byte[] decode = Base64.decodeBase64(encode);
        byte[] decipherByte = cipher.doFinal(decode);
        String decipherText = new String(decipherByte);
        System.out.println("解密：" + decipherText);
    }
}
