package edu.hdu.plugin.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import edu.hdu.plugin.model.Rule;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

import java.util.List;

@Mapper
public interface RuleMapper extends BaseMapper<Rule> {
    @Select("select * from rule;")
    List<Rule> selectAll();
}
