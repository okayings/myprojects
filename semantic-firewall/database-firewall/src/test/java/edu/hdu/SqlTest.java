package edu.hdu;

import au.com.bytecode.opencsv.CSVReader;
import au.com.bytecode.opencsv.CSVWriter;
import edu.hdu.utils.SqlInjectionUtils;
import org.junit.jupiter.api.Test;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.FileReader;
import java.io.FileWriter;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Pattern;

import static edu.hdu.utils.SqlInjectionUtils.isValidSQL;

public class SqlTest {
    @Test
    public void testSqlTxt() throws Exception {
        BufferedReader bufferedReader=new BufferedReader(new FileReader("E:\\sqltest\\sqlInjection.sql"));
        BufferedWriter bufferedWriter=new BufferedWriter(new FileWriter("E:\\sqltest\\sqlInjectionResult.txt"));
        CSVWriter csvWriter=new CSVWriter(new FileWriter("E:\\sqltest\\sqlInjectionResult.csv"));
        List<String[]> sqlList=new ArrayList<>();
        String sql;
        int legalCount=0;
        int illegalCount=0;
        while ((sql=bufferedReader.readLine())!=null){
            int isInject = SqlInjectionUtils.sqlInjectionCheck(sql);
            if (isInject==1){
                sql+=",insecure";
                sqlList.add(new String[]{sql,"insecure"});
                illegalCount++;
            }else {
                sql+=",secure";
                sqlList.add(new String[]{sql,"secure"});
                legalCount++;
            }
            System.out.println(sql);
            bufferedWriter.write(sql);
            bufferedWriter.newLine();

        }
        bufferedWriter.flush();
        bufferedWriter.close();
        bufferedReader.close();
        int total=legalCount+illegalCount;
        System.out.println("sql语句总数:"+total);
        System.out.println("合法的sql语句数量:"+legalCount);
        System.out.println("非法的sql语句数量:"+illegalCount);
        System.out.println("sql注入校验的成功率:"+(double)legalCount/total);
        csvWriter.writeAll(sqlList);
        csvWriter.flush();
        csvWriter.close();
    }

    @Test
    public void testTxt() throws Exception {
        BufferedReader bufferedReader=new BufferedReader(new FileReader("E:\\sqltest\\test.txt"));
        String sql;
        int legalCount=0;
        int illegalCount=0;
        while ((sql=bufferedReader.readLine())!=null){
            int isInject = SqlInjectionUtils.sqlInjectionCheck(sql);
            if (isInject==1){
                sql+=",insecure";
                illegalCount++;
            }else {
                sql+=",secure";
                legalCount++;
            }
            System.out.println(sql);
        }
        bufferedReader.close();
        int total=legalCount+illegalCount;
        System.out.println("sql语句总数:"+total);
        System.out.println("合法的sql语句数量:"+legalCount);
        System.out.println("非法的sql语句数量:"+illegalCount);
        System.out.println("准确率:"+(double)illegalCount/total);
    }
    @Test
    public void testSqlCsv() throws Exception {
        CSVReader csvReader=new CSVReader(new FileReader("E:\\sqltest\\Modified_SQL_Dataset.csv"));
        CSVWriter csvWriter=new CSVWriter(new FileWriter("E:\\sqltest\\result2.csv"));
        BufferedWriter bufferedWriter=new BufferedWriter(new FileWriter("E:\\sqltest\\result2.txt"));
//        CSVReader csvReader=new CSVReader(new FileReader("E:\\sqltest\\sqlnew.csv"));
//        CSVWriter csvWriter=new CSVWriter(new FileWriter("E:\\sqltest\\result3.csv"));
//        BufferedWriter bufferedWriter=new BufferedWriter(new FileWriter("E:\\sqltest\\result3.txt"));
        List<String[]> sqlList = csvReader.readAll();
        int legalCount=0;
        int illegalCount=0;
        sqlList.remove(0);//去除第一行
        for (int i=0;i<sqlList.size();i++) {
            String sql=sqlList.get(i)[0];
            int isInject = SqlInjectionUtils.sqlInjectionCheck(sql);
            if (isInject==1){
                sql+=",insecure";
                sqlList.set(i,new String[]{sql,"insecure"});
                illegalCount++;
            }else {
                sql+=",secure";
                sqlList.set(i,new String[]{sql,"secure"});
                legalCount++;
            }
            System.out.println(sql);
            bufferedWriter.write(sql);
            bufferedWriter.newLine();
        }
        bufferedWriter.flush();
        bufferedWriter.close();
        csvReader.close();
        int total=legalCount+illegalCount;
        System.out.println("sql语句总数:"+total);
        System.out.println("合法的sql语句数量:"+legalCount);
        System.out.println("非法的sql语句数量:"+illegalCount);
        System.out.println("sql注入校验的成功率:"+(double)illegalCount/total);
        csvWriter.writeAll(sqlList);
        csvWriter.flush();
        csvWriter.close();
    }






    @Test
    public void finalTest() throws Exception {
        CSVReader csvReader=new CSVReader(new FileReader("E:\\sqltest\\Modified_SQL_Dataset.csv"));
        List<String[]> sqlList = csvReader.readAll();
        int accurateCount=0;
        int inaccurateCount=0;
        int legalCount=0;
        int illegalCount=0;
        int count=0;
        sqlList.remove(0);//去除第一行
        for (String[] strings : sqlList) {
            count++;
            String sql = strings[0];
            int label=Integer.parseInt(strings[1]);
            int isInject = SqlInjectionUtils.sqlInjectionCheck(sql);
            if (isInject==1) {
                illegalCount++;
            } else {
                legalCount++;
            }
            if (label==isInject) {
                accurateCount++;
            }
            if (label==1&&isInject==0){
                inaccurateCount++;
                if (isValidSQL(sql)){
                    System.out.println(sql);
                }
            }
        }
        csvReader.close();
        int total=legalCount+illegalCount;
        System.out.println("sql语句总数:"+total);
        System.out.println("合法的sql语句数量:"+legalCount);
        System.out.println("非法的sql语句数量:"+illegalCount);
        System.out.println("未判断出的注入语句数量:"+inaccurateCount);
        System.out.println("准确率:"+(double)accurateCount/total);
    }


}
