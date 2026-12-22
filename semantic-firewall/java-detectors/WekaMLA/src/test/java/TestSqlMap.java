import org.junit.Test;
import weka.classifiers.Evaluation;
import weka.classifiers.meta.FilteredClassifier;
import weka.core.Instances;
import weka.core.SerializationHelper;
import weka.core.converters.ConverterUtils;

import java.util.ArrayList;
import java.util.Currency;
import java.util.List;

/**
 * ClassName: TestSqlMap
 * Package: PACKAGE_NAME
 * DESCRIPTION :
 *
 * @Author :WZY
 * @Create:2023/10/23 - 12:05
 * @Version: v1.0
 */
public class TestSqlMap {

    @Test
    public void testSqlmap()throws Exception {
        FilteredClassifier fc = (FilteredClassifier) SerializationHelper.read("src/main/resources/trained-Classifier/fc1.model");
        //   System.out.println(fc.toString());
        //   Instances data = ConverterUtils.DataSource.read("src/main/resources/sqlData/MMM.arff");
        Instances testData = ConverterUtils.DataSource.read("src/main/resources/sqlData/Sqlmap.arff");
        //设置第二列为标签列
        //   data.setClassIndex(1);
        testData.setClassIndex(1);

        List<Integer> list = new ArrayList<>() ;

        double sum1 = 0 , sum2 = 0 ,sum3 = 0 , sum4 = 0 ;
        for(int i = 0 ; i < testData.numInstances() ; i++){
            if(fc.classifyInstance(testData.instance(i)) > 0.5 && testData.instance(i).classValue() == 1 ) {
           //     list.add(i) ;
                sum1++;
            }
            else if(fc.classifyInstance(testData.instance(i)) > 0.5 && testData.instance(i).classValue() == 0) {
            //   list.add(i);
                sum3++;
            }
            if(fc.classifyInstance(testData.instance(i)) < 0.5 && testData.instance(i).classValue() == 0 ) {
                sum2++;
             //   list.add(i) ;
            }
            else if(fc.classifyInstance(testData.instance(i)) < 0.5 &&  testData.instance(i).classValue() == 1){
                sum4++ ;    //因为所有标签都是1.然后这个是输出哪些是不行的语句的index
             //   System.out.println(i);
                list.add(i) ;
            }

        }


        Evaluation eval = new Evaluation(testData) ;
        eval.evaluateModel(fc,testData) ;

        System.out.println("训练数据f1score：" + eval.fMeasure(1));
        System.out.println("训练数据的precision：" + eval.precision(1)); //错误率
        System.out.println("训练数据的错误率：" + eval.errorRate()); //错误率
        System.out.println("训练数据的recall：" + eval.recall(1)); //错误率

        System.out.println("混淆矩阵" + eval.toMatrixString());
        System.out.println("混淆矩阵" + eval.confusionMatrix());


        for(int i = 0 ; i < list.size() ; i++){
            System.out.println(testData.instance(i));
        }
        System.out.println(list.size());
//        int count =0 ;
//        for(int i = 0 ; i < testData.numInstances() ; i++){
//            if(testData.instance(i).classValue() == 0){
//                System.out.println(testData.instance(i));
//                count++ ;
//            }
//        }
//        System.out.println(count);
    }


    @Test
//是fc1和fc的区别
    public void testWhy() throws Exception {
        FilteredClassifier fc = (FilteredClassifier) weka.core.SerializationHelper.read("src/main/resources/trained-Classifier/fc1.model");
        //   System.out.println(fc.toString());
        //   Instances data = ConverterUtils.DataSource.read("src/main/resources/sqlData/MMM.arff");
        Instances data2 = ConverterUtils.DataSource.read("src/main/resources/sqlData/Sqlmap.arff");
        data2.setClassIndex(1);

        Evaluation eval = new Evaluation(data2) ;
        eval.evaluateModel(fc,data2) ;

        System.out.println("测试数据的f1score：" + eval.fMeasure(1));
        System.out.println("测试数据precision：" + eval.precision(1)); //错误率
        System.out.println("测试数据的错误率：" + eval.errorRate()); //错误率
        System.out.println("测试数据的recall：" + eval.recall(1)); //错误率
        System.out.println("混淆矩阵" + eval.toMatrixString());

        System.out.println("------------------------------------");
    }

    @Test
    public void TestTime() throws Exception {
        FilteredClassifier fc = (FilteredClassifier) weka.core.SerializationHelper.read("src/main/resources/trained-Classifier/fc1.model");
      //  FilteredClassifier fc = (FilteredClassifier) weka.core.SerializationHelper.read("src/main/resources/trained-Classifier/fc1.model");
        Instances data2 = ConverterUtils.DataSource.read("src/main/resources/sqlData/M.arff");
        long stime = System.currentTimeMillis();
        data2.setClassIndex(1);
        Evaluation eval = new Evaluation(data2) ;
        eval.evaluateModel(fc,data2) ;
        long etime = System.currentTimeMillis();
        System.out.println(etime-stime + "毫秒") ;
        System.out.println("测试数据的f1score：" + eval.fMeasure(1));
        System.out.println("测试数据precision：" + eval.precision(1)); //错误率
        System.out.println("测试数据的错误率：" + eval.errorRate()); //错误率
        System.out.println("测试数据的recall：" + eval.recall(1)); //错误率
        System.out.println("混淆矩阵" + eval.toMatrixString());
    }
}
