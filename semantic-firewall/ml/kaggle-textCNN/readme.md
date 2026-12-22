使用方式是传到kaggle上，把数据集也传上去然后数据集路径修改一下。

文件1和文件2代码一样，但是2训练完了，1训练网断了。仅此而已，notebook结果好看而已。

文件三，4是加上了tokennizer的保存，以及调用，还有是对单一sql的判断。

现在唯一剩下模型的调用是会在kaggle上死机的

现在模型的保存，加载，tokennizer的保存，加载，还有单个sql的处理然后判断都解决了，不对，还剩下模型的加载，死机了。

sql的处理是先tokennizer，然后再padding，然后输入模型中进行向量化以及网络的判断，最后softmax输出。

Golve的embedding层，先是取出预训练txt的内容，建立词和词向量的映射，然后再建立矩阵，每一行都是一个单词和对应的词向量，这样就可以查表进行句子向量化，再用只定义宽度的1dCNN卷积。

TextCNN的原理，就是限定输入的字符串长度，然后embedding，然后选取很多1d的卷积核，然后将这些结果池化后拼接在一起，然后再Dense层。

LSTM也差不多，只不过加了注意力机制，这个暂时不懂。

版本五是解决tfidf以及bert形成的一维句子向量，修改TextCNN，GRU+CNN 以及attention和LSTM的输入格式，修改卷积的宽度以及其他的输入参数，reshape输入的维度等。

其实bert的dense层以及不需要拼接了，和TFIDF的向量化是一样的，所以这样子就结束了，那么下学期做一下消融实验。





我的理解，使用embeding层，是将句子向量变成二维向量，那么使用一维卷积可以理解，那么LSTM是如何实现的？也是对每一行进行LSTM而已，然后再打平就行了，卷积是二维降到一维，LSTM和GRU都是不降维，但是后面再进行降维。从模型的summary的ouput可以看出。还有点不清晰，但是我认为搞清楚没什么问题

至于怎么修改这个网络去适应一维的向量，就是改变输入格式，去掉embedding，然后reshape一下向量，增加一个维度，然后输入。卷积的宽度以及attention机制的大小也要限制。那么效果也还可以。





my work中的

![image-20240119155157109](C:\Users\wzyxi\AppData\Roaming\Typora\typora-user-images\image-20240119155157109.png)







![44967c2ad852c855a75f60f8679e490(1)](C:\Users\wzyxi\Desktop\图片\44967c2ad852c855a75f60f8679e490(1).jpg)



解决的问题是

1. 一维卷积处理这个二维向量我理解，LSTM不是处理一维向量的吗？：确实如此，LSTM确实是对行进行处理的，attention里面进行了降维处理
2. 如何将一维向量输入到原来的处理二维的网络中处理，那么改变输入维度，去掉embedding，修改卷积宽度和attention参数，就可以了。效果也还行。





#### embedding流程：

##### 先是对句子分词，获取token和对应的id（这个word_index是存储再分词器中的），创建整个token范围大小为行，向量维度为列的矩阵，然后根据预训练词典，填充这个矩阵，以后向量就是照着这个矩阵获取向量。那么网络的输入是这个句子每个token在词嵌入矩阵中对应的索引！不是单词，是根据索引找到向量的。那么sqlparse可以解析成句子，然后再分词，不然没办法映射单词成索引诶。但索引只要能唯一区分开就行。tokennize就行。

[RNN：timestep、inputsize、Batchsize的区别「建议收藏」-腾讯云开发者社区-腾讯云 (tencent.com)](https://cloud.tencent.com/developer/article/2062878)

