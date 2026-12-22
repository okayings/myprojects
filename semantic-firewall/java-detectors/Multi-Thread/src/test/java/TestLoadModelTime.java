import org.junit.Test;
import weka.classifiers.meta.FilteredClassifier;
import weka.classifiers.trees.J48;
import weka.core.DenseInstance;
import weka.core.Instance;
import weka.core.Instances;
import weka.core.converters.ConverterUtils;
import weka.filters.Filter;
import weka.filters.unsupervised.attribute.StringToWordVector;

import java.io.FileInputStream;
import java.io.IOException;
import java.io.ObjectInputStream;

/**
 * ClassName: TestLoadModelTime
 * Package: PACKAGE_NAME
 * DESCRIPTION :
 *
 * @Author :WZY
 * @Create:2023/8/22 - 19:52
 * @Version: v1.0
 */

//加载模型两百多毫秒，时间主要花在向量化上了，问题也不在new一个task，要把Instance解决掉
public class TestLoadModelTime {


    @Test
    public void testLoadModelTime() throws Exception {
        long stime = System.currentTimeMillis();
        String sql = "SELECT wide ( s )  FROM west" ;
        FilteredClassifier fc = (FilteredClassifier) weka.core.SerializationHelper.read("src/main/resources/trained-Classifier/fc.model");
        Instances demo = ConverterUtils.DataSource.read("src/main/resources/sqlData/demo.arff");
        demo.setClassIndex(1);
        Instance instance = new DenseInstance(2);
        //借助trainData2的格式
        instance.setDataset(demo);
        instance.setValue(0, sql);
        instance.setValue(1, "1");   //没有这个会报错
        //  System.out.println("原始数据" + instance);
        demo.add(1, instance);
        // System.out.println(trainData.instance(1));
        demo.setClassIndex(1);
        double result = fc.classifyInstance(demo.instance(1)) ;
        if(result < 0.5)
            System.out.println("这个是一个安全的Sql语句");
        if(result > 0.5)
            System.out.println("这是一个危险的Sql注入语句");
    }
}
