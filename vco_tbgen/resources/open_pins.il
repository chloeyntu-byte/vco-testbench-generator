; Pins of a schematic hierarchy that no net reaches, as saved on disk (cells of the DUT library only).
procedure(tbgenOpenPins(out lib cell view seen)
 let((cv master)
  unless(seen[strcat(cell "/" view)]
   seen[strcat(cell "/" view)]=t
   when(ddGetObj(lib cell view)
    cv=dbOpenCellViewByType(lib cell view "schematic" "r")
    when(cv
     foreach(inst cv~>instances
      master=inst~>master
      when(master && inst~>libName!="basic" && inst~>purpose!="pin"
       foreach(term master~>terminals
        unless(exists(it inst~>instTerms and(it~>name==term~>name it~>net))
         fprintf(out "%s\t%s\t%s\t%s\n" cell inst~>name inst~>cellName term~>name)))
       when(inst~>libName==lib tbgenOpenPins(out lib inst~>cellName view seen))))
     dbClose(cv)))))
)
