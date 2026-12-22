import org.junit.Test;

import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * ClassName: TestMLThreadPool
 * Package: PACKAGE_NAME
 * DESCRIPTION :
 *
 * @Author :WZY
 * @Create:2023/8/22 - 18:43
 * @Version: v1.0
 */
public class TestMLThreadPool {
    @Test
    public void testMLHtreadPool() throws ExecutionException, InterruptedException {
        long stime = System.currentTimeMillis();
        ExecutorService threadPool = InitThreadPool.getInstance() ;
        for(int i = 0 ; i < 100 ;i++) {
            Future<String> future = threadPool.submit(new MLUse("SELECT * FROM USER WHERE id = 10"));
            String result = future.get() ;
            System.out.println(result);
        }
        long etime = System.currentTimeMillis();
        System.out.printf("执行时长：%d 毫秒.", (etime - stime));
    }

    @Test
    public void testThreadPoolPerform() throws InterruptedException {
        long stime = System.currentTimeMillis();
        ExecutorService executorService = InitThreadPool.getInstance() ;
        for(int i = 0 ; i < 100 ;i++) {
            executorService.submit(new MLUse("SELECT * FROM USER WHERE id = 10"));
        }
        executorService.shutdown();
        executorService.awaitTermination(Integer.MAX_VALUE, TimeUnit.DAYS);
        long etime = System.currentTimeMillis();
        System.out.printf("执行时长：%d 毫秒.", (etime - stime));
    }

    @Test
    public void testNoPollPerform() throws Exception {
        long stime = System.currentTimeMillis();
        for(int i = 0 ; i < 100 ; i++) {
            new MLUse("SELECT * FROM USER WHERE id = 10").call();
        }
        long etime = System.currentTimeMillis();
        System.out.printf("执行时长：%d 毫秒.", (etime - stime));
    }
}
