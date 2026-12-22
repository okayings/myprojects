package edu.hdu.utils;

import lombok.extern.slf4j.Slf4j;
import weka.classifiers.meta.FilteredClassifier;
import weka.core.DenseInstance;
import weka.core.Instance;
import weka.core.Instances;
import weka.core.converters.ConverterUtils;

import java.util.regex.Pattern;

@Slf4j
public class SqlInjectionUtils {
    public static int sqlInjectionCheck(String sql) throws Exception {
        FilteredClassifier fc = (FilteredClassifier) weka.core.SerializationHelper.read("src/main/resources/trained-Classifier/fc1.model");
        Instances demo = ConverterUtils.DataSource.read("src/main/resources/sqlData/demo.arff");
        demo.setClassIndex(1);
        Instance instance = new DenseInstance(2);
        instance.setDataset(demo);
        instance.setValue(0, sql);
        instance.setValue(1, "1");   //没有这个会报错
        demo.add(1, instance);
        demo.setClassIndex(1);
        double result = fc.classifyInstance(demo.instance(1));
        if (result < 0.5) {
            return 0;
        } else {
            return 1;
        }
    }
    public static boolean isValidSQL(String sql) {
        String pattern = "(?i)\\b(SELECT|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER)\\b.*";
        return Pattern.matches(pattern, sql);
    }
}
